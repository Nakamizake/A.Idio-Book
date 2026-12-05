"""Cache de audio em duas camadas — e a segunda **e** o arquivo de export.

    A — quente   PCM cru s16le + indice por frase.  Append trivial, seek O(1),
                 zero codec. E o que o pre-render (M5) escreve.
    B — duravel  MP3 mono 48 kbps por capitulo.     Toca, faz seek instantaneo,
                 e e exatamente o arquivo que ele baixa em "ouvir depois".

Camada B completa -> camada A pode ser descartada e a sessao ONNX descarregada:
tocar um livro ja preparado passa a custar ~150 MB de RAM e CPU quase zero.

## Tres decisoes que valem explicacao

**Por que o shard e o CAPITULO e nao a frase.** `base.py` diz que o `ord` da
frase e o que enderecca o audio, e e verdade — mas como chave *dentro* do
indice. Um arquivo por frase daria 23.966 arquivos so no `ulysses.pdf`, e o
NTFS cobra caro por isso (o custo e por arquivo, nao por byte). Um `.pcm` por
capitulo com um indice ao lado da o mesmo seek O(1) sem essa conta.

**Por que o indice e JSONL e nao o `.idx.json` do plano.** Um JSON completo
teria que ser reescrito a cada frase; num capitulo de 8.000 frases isso e
O(n²) — gigabytes de escrita pra guardar 300 KB. Append de uma linha por frase
custa o mesmo do comeco ao fim, e uma linha truncada por queda de energia se
descarta na leitura. O formato mudou; a propriedade que o plano queria (seek
O(1)) e a mesma.

**Por que o indice manda no PCM, e nao o contrario.** Se o processo morrer no
meio de um capitulo, o `.pcm` pode ter bytes que o indice nao conhece. Na
reabertura o PCM e **truncado** ate a ultima frase indexada. E o que torna o
render retomavel sem nenhum "voce quer continuar?": ele so recomeca do que
ficou meio gravado.

⚠️ Este cache e **descartavel** — apagar so custa re-sintetizar. E o oposto do
`cache/parse`, que para livro OCRado e a unica copia do texto.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from aidiobook import paths
from aidiobook.tts.base import de_int16, para_int16, silencio

log = logging.getLogger(__name__)

PCM_DTYPE = np.int16
BYTES_POR_AMOSTRA = 2

# libsndfile 1.2.2 (medido nesta wheel): CBR, 0 = 161 kbps ... 0,99 = 8 kbps.
# 0,75 da exatamente os 48 kbps mono que o §5 do PLANO pediu.
# 1.0 levanta LibsndfileError — dai o teto.
MP3_QUALIDADE = 0.75
MP3_QUALIDADE_MAX = 0.99

# Constante e nao literal por causa do teste: verificar a ordem de poda com
# `limite_gb` de verdade exigiria escrever gigabytes em disco a cada rodada.
BYTES_POR_GB = 1024**3

# `book_id` = SHA-256 hex do `library/scanner.py`. Usado por `limpar_livro`,
# que e a unica funcao daqui que apaga uma arvore inteira a mando de fora.
_BOOK_ID = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class Trecho:
    """Onde uma frase mora dentro do `.pcm` do capitulo."""

    ord: int
    inicio: int  # em AMOSTRAS, nao em bytes
    n: int

    @property
    def offset_bytes(self) -> int:
        return self.inicio * BYTES_POR_AMOSTRA

    def segundos(self, sample_rate: int) -> float:
        return self.n / sample_rate if sample_rate else 0.0


@dataclass(frozen=True)
class Passo:
    """Uma frase na trilha de um capitulo, e o silencio que vem depois dela.

    O silencio e **decisao nossa** e nao sobra do modelo: `tts.base` apara o
    padding das pontas justamente pra que a pausa entre frases venha de
    `leitor.pausa_entre_frases_ms` e a de fim de paragrafo de
    `pausa_entre_paragrafos_ms`.
    """

    ord: int
    pausa_ms: int = 0


@dataclass
class Indice:
    """O indice de um capitulo: `ord` -> `Trecho`, mais o total de amostras."""

    trechos: dict[int, Trecho] = field(default_factory=dict)
    amostras: int = 0  # ate onde o PCM e valido

    def __contains__(self, ord_: int) -> bool:
        return ord_ in self.trechos

    def __len__(self) -> int:
        return len(self.trechos)


def _ler_indice(caminho: Path) -> Indice:
    """Le o `.idx.jsonl`. Linha ilegivel encerra a leitura, nao a derruba.

    Encerra em vez de pular porque a unica linha corrompida possivel e a
    ULTIMA (escrita cortada no meio). Uma linha ruim no meio significaria
    arquivo adulterado, e ai continuar lendo seria pior do que parar.
    """
    idx = Indice()
    if not caminho.exists():
        return idx
    with caminho.open("r", encoding="utf-8") as fh:
        for linha in fh:
            linha = linha.strip()
            if not linha:
                continue
            try:
                d = json.loads(linha)
                trecho = Trecho(ord=int(d["o"]), inicio=int(d["s"]), n=int(d["n"]))
            except (json.JSONDecodeError, KeyError, TypeError, ValueError):
                log.warning("indice %s truncado — retomando de %d frases", caminho.name, len(idx))
                break
            idx.trechos[trecho.ord] = trecho
            idx.amostras = max(idx.amostras, trecho.inicio + trecho.n)
    return idx


# --------------------------------------------------------------------------- #
#  Escrita de um capitulo
# --------------------------------------------------------------------------- #
class EscritaDeCapitulo:
    """Append de frases no `.pcm` de um capitulo. Use como context manager."""

    def __init__(self, pcm: Path, idx: Path, sample_rate: int) -> None:
        self._pcm = pcm
        self._idx = idx
        self.sample_rate = sample_rate
        self.indice = _ler_indice(idx)
        self._fh_pcm = None
        self._fh_idx = None
        self._aberto = False

    def abrir(self) -> EscritaDeCapitulo:
        """Prepara a escrita. `with` chama isto; o pre-render (M5) chama na mao,
        porque ele mantem varios capitulos abertos ao mesmo tempo e o `with` nao
        serve pra tempo de vida que nao e um bloco.

        Os arquivos so nascem na PRIMEIRA frase gravada. O pre-render abre todo
        capitulo da janela so pra perguntar "isto ja esta em cache?", e criar
        aqui deixaria um rastro de `.pcm` de 0 byte na pasta dele — que alem de
        sujeira faria a poda contar capitulo nunca renderizado como camada A.
        """
        self._pcm.parent.mkdir(parents=True, exist_ok=True)
        self._truncar_ate_o_indice()
        self._aberto = True
        return self

    def _arquivos(self) -> tuple:
        if self._fh_pcm is None or self._fh_idx is None:
            self._fh_pcm = self._pcm.open("ab")
            self._fh_idx = self._idx.open("a", encoding="utf-8")
        return self._fh_pcm, self._fh_idx

    def __enter__(self) -> EscritaDeCapitulo:
        return self.abrir()

    def _truncar_ate_o_indice(self) -> None:
        """Descarta bytes que o indice nao conhece (ver o topo do modulo)."""
        if not self._pcm.exists():
            return
        esperado = self.indice.amostras * BYTES_POR_AMOSTRA
        real = self._pcm.stat().st_size
        if real == esperado:
            return
        log.info(
            "%s tinha %d bytes alem do indice — truncando para %d",
            self._pcm.name,
            real - esperado,
            esperado,
        )
        with self._pcm.open("r+b") as fh:
            fh.truncate(esperado)

    def ja_tem(self, ord_: int) -> bool:
        """Esta frase ja esta gravada? E o que torna o render retomavel."""
        return ord_ in self.indice

    def gravar(self, ord_: int, audio: np.ndarray) -> Trecho:
        """Acrescenta uma frase. Devolve onde ela ficou.

        Grava o PCM e SO ENTAO a linha do indice, com flush nos dois: se a
        ordem fosse a inversa, uma queda no meio deixaria o indice apontando
        pra bytes que nunca existiram — e ai o truncamento da reabertura nao
        teria como consertar.
        """
        if not self._aberto:  # pragma: no cover
            raise RuntimeError("use `with cache.abrir_capitulo(...) as e:`")

        fh_pcm, fh_idx = self._arquivos()
        dados = para_int16(audio)
        trecho = Trecho(ord=ord_, inicio=self.indice.amostras, n=len(dados))

        fh_pcm.write(dados.tobytes())
        fh_pcm.flush()
        fh_idx.write(json.dumps({"o": trecho.ord, "s": trecho.inicio, "n": trecho.n}) + "\n")
        fh_idx.flush()

        self.indice.trechos[ord_] = trecho
        self.indice.amostras += trecho.n
        return trecho

    @property
    def segundos(self) -> float:
        return self.indice.amostras / self.sample_rate if self.sample_rate else 0.0

    def fechar(self) -> None:
        """Fecha os arquivos. Idempotente."""
        for fh in (self._fh_pcm, self._fh_idx):
            if fh is not None:
                fh.close()
        self._fh_pcm = self._fh_idx = None
        self._aberto = False

    def __exit__(self, *_exc: object) -> None:
        self.fechar()


# --------------------------------------------------------------------------- #
#  O cache de um livro num perfil
# --------------------------------------------------------------------------- #
class CacheDeAudio:
    """Audio de UM livro renderizado com UM perfil de voz.

    O perfil entra no caminho porque o audio depende dele: trocar a voz e reusar
    o cache faria o livro trocar de narrador no meio do capitulo. A versao do
    parser tambem entra — se o `cleaner` mudar, os `ord` das frases mudam de
    lugar e o indice inteiro passaria a apontar pro texto errado.
    """

    def __init__(
        self,
        book_id: str,
        *,
        chave_perfil: str,
        sample_rate: int,
        parser_versao: int,
        raiz: Path | None = None,
        descricao: dict | None = None,
    ) -> None:
        self.book_id = book_id
        self.sample_rate = sample_rate
        base = raiz if raiz is not None else paths.dir_cache_audio()
        self.caminho = base / book_id / f"{chave_perfil}-p{parser_versao}"
        self._descricao = descricao or {}
        self._parser_versao = parser_versao

    # -- arquivos ----------------------------------------------------------- #
    def _pcm(self, cap: int) -> Path:
        return self.caminho / f"cap{cap:04d}.pcm"

    def _idx(self, cap: int) -> Path:
        return self.caminho / f"cap{cap:04d}.idx.jsonl"

    def mp3(self, cap: int) -> Path:
        # `cap` e o `Chapter.idx`, 0-based — o primeiro capitulo e `cap0000.mp3`.
        # Isto e artefato de cache, nao o arquivo que ele baixa: quem nomeia
        # pra humano ("03 - A Travessia.mp3") e o export do M7.
        return self.caminho / f"cap{cap:04d}.mp3"

    @property
    def manifesto(self) -> Path:
        return self.caminho / "render.json"

    def preparar(self, *, pausas: dict[str, int] | None = None) -> None:
        """Cria a pasta e escreve o manifesto. Idempotente.

        O manifesto nao e usado pra decidir nada — o que identifica o cache e o
        caminho. Ele existe pra que abrir a pasta em `%LOCALAPPDATA%` e
        descobrir com qual voz e qual velocidade aquilo foi gerado seja
        possivel sem ler codigo. Suporte remoto de um nao-desenvolvedor comeca
        por conseguir olhar um arquivo.
        """
        self.caminho.mkdir(parents=True, exist_ok=True)
        dados = {
            "book_id": self.book_id,
            "sample_rate": self.sample_rate,
            "parser_versao": self._parser_versao,
            "pausas_ms": pausas or {},
            "gerado_em": time.strftime("%Y-%m-%d %H:%M:%S"),
            **self._descricao,
        }
        tmp = self.manifesto.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(dados, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.manifesto)

    # -- camada A ----------------------------------------------------------- #
    def indice(self, cap: int) -> Indice:
        return _ler_indice(self._idx(cap))

    def abrir_capitulo(self, cap: int) -> EscritaDeCapitulo:
        self.caminho.mkdir(parents=True, exist_ok=True)
        return EscritaDeCapitulo(self._pcm(cap), self._idx(cap), self.sample_rate)

    def ler(self, cap: int, ord_: int, *, indice: Indice | None = None) -> np.ndarray | None:
        """Le UMA frase do cache. `None` = nao esta gravada.

        Aceita um `Indice` pronto porque o feeder do M5 le frase apos frase e
        reparsear o `.jsonl` a cada uma seria absurdo.
        """
        idx = indice if indice is not None else self.indice(cap)
        trecho = idx.trechos.get(ord_)
        pcm = self._pcm(cap)
        if trecho is None or not pcm.exists():
            return None
        with pcm.open("rb") as fh:
            fh.seek(trecho.offset_bytes)
            cru = fh.read(trecho.n * BYTES_POR_AMOSTRA)
        if len(cru) < trecho.n * BYTES_POR_AMOSTRA:  # arquivo mexido por fora
            log.warning("cap %d frase %d: PCM menor que o indice", cap, ord_)
            return None
        return de_int16(np.frombuffer(cru, dtype=PCM_DTYPE))

    def descartar_pcm(self, cap: int) -> int:
        """Apaga a camada A de um capitulo. So faz sentido com o MP3 pronto."""
        liberado = 0
        for p in (self._pcm(cap), self._idx(cap)):
            if p.exists():
                liberado += p.stat().st_size
                p.unlink()
        return liberado

    # -- camada B ----------------------------------------------------------- #
    def tem_mp3(self, cap: int) -> bool:
        return self.mp3(cap).exists()

    def escrever_mp3(
        self,
        cap: int,
        trilha: Iterable[Passo],
        *,
        qualidade: float = MP3_QUALIDADE,
    ) -> Path:
        """Monta o MP3 do capitulo a partir dos shards + as pausas da trilha.

        Escreve **em fluxo**: um capitulo de 30 min sao ~86 MB em int16, e
        montar o array inteiro na memoria antes de codificar seria carregar o
        livro na RAM — exatamente o que a restricao no. 2 proibe.

        Monta na ordem da TRILHA, nao na ordem fisica do `.pcm`: quem manda na
        ordem de leitura e o documento, e um re-render parcial pode ter gravado
        frases fora de ordem no arquivo.
        """
        import soundfile as sf

        idx = self.indice(cap)
        alvo = self.mp3(cap)
        tmp = alvo.with_suffix(".mp3.tmp")
        alvo.parent.mkdir(parents=True, exist_ok=True)

        faltando = 0
        with sf.SoundFile(
            tmp,
            mode="w",
            samplerate=self.sample_rate,
            channels=1,
            format="MP3",
            subtype="MPEG_LAYER_III",
            bitrate_mode="CONSTANT",
            compression_level=min(qualidade, MP3_QUALIDADE_MAX),
        ) as saida:
            for passo in trilha:
                audio = self.ler(cap, passo.ord, indice=idx)
                if audio is None:
                    # Frase que nao sintetizou (engine falhou nela). Nao aborta
                    # o capitulo: perder uma frase e ruim, perder as 500 e pior.
                    faltando += 1
                    continue
                saida.write(audio)
                if passo.pausa_ms > 0:
                    saida.write(silencio(passo.pausa_ms, self.sample_rate))

        if faltando:
            log.warning("cap %d: %d frases sem audio no cache", cap, faltando)
        tmp.replace(alvo)
        return alvo

    # -- tamanho ------------------------------------------------------------ #
    def bytes_em_disco(self) -> int:
        if not self.caminho.exists():
            return 0
        return sum(p.stat().st_size for p in self.caminho.rglob("*") if p.is_file())


# --------------------------------------------------------------------------- #
#  Poda (cache.limite_gb)
# --------------------------------------------------------------------------- #
@dataclass
class Poda:
    antes_bytes: int = 0
    depois_bytes: int = 0
    pcm_apagados: int = 0
    mp3_apagados: int = 0

    @property
    def liberado_bytes(self) -> int:
        return self.antes_bytes - self.depois_bytes


def _arquivos(raiz: Path, sufixos: tuple[str, ...]) -> list[Path]:
    if not raiz.exists():
        return []
    achados = [p for p in raiz.rglob("*") if p.is_file() and p.name.endswith(sufixos)]
    # mtime e nao atime de proposito: o Windows desliga a atualizacao de atime
    # por padrao (`NtfsDisableLastAccessUpdate`), entao atime seria um LRU que
    # nao mede nada. mtime = "quando isto foi renderizado", que como
    # aproximacao de "ha quanto tempo nao interessa" e honesta.
    achados.sort(key=lambda p: p.stat().st_mtime)
    return achados


def _grupo_pcm(pcm: Path) -> Iterator[Path]:
    yield pcm
    idx = pcm.with_name(pcm.name.replace(".pcm", ".idx.jsonl"))
    if idx.exists():
        yield idx


def podar(limite_gb: int, *, raiz: Path | None = None) -> Poda:
    """Derruba o cache de audio ate caber em `limite_gb`. Tres passadas.

    A ordem nao e arbitraria — e o custo de reconstruir cada coisa:

    1. **PCM de capitulo que ja tem MP3.** Custa zero: o MP3 toca igual e faz
       seek igual. E literalmente o "camada B completa -> camada A descartada"
       do §5 do PLANO.
    2. **MP3 mais antigo.** Custa remontar do PCM, se ele ainda existir.
    3. **PCM sem MP3, do mais antigo.** Custa re-sintetizar, que na voz
       escolhida (RTF 0,63) e o item mais caro do projeto. Por isso e o ultimo.
    """
    base = raiz if raiz is not None else paths.dir_cache_audio()
    resultado = Poda()
    if not base.exists():
        return resultado

    limite = max(0, limite_gb) * BYTES_POR_GB
    total = sum(p.stat().st_size for p in base.rglob("*") if p.is_file())
    resultado.antes_bytes = resultado.depois_bytes = total
    if total <= limite:
        return resultado

    def apagar(p: Path) -> None:
        nonlocal total
        try:
            total -= p.stat().st_size
            p.unlink()
        except OSError as exc:
            log.warning("nao consegui apagar %s: %s", p, exc)

    pcms = _arquivos(base, (".pcm",))
    com_mp3 = [p for p in pcms if p.with_suffix(".mp3").exists()]
    sem_mp3 = [p for p in pcms if not p.with_suffix(".mp3").exists()]

    for grupo in (com_mp3, _arquivos(base, (".mp3",)), sem_mp3):
        for arquivo in grupo:
            if total <= limite:
                break
            if arquivo.suffix == ".mp3":
                resultado.mp3_apagados += 1
                apagar(arquivo)
            else:
                resultado.pcm_apagados += 1
                for p in list(_grupo_pcm(arquivo)):
                    apagar(p)
        if total <= limite:
            break

    resultado.depois_bytes = total
    log.info(
        "poda do cache de audio: %.1f -> %.1f GB (%d PCM, %d MP3)",
        resultado.antes_bytes / 1024**3,
        resultado.depois_bytes / 1024**3,
        resultado.pcm_apagados,
        resultado.mp3_apagados,
    )
    return resultado


@dataclass
class LivroNoCache:
    """Um livro que ja tem MP3 de capitulo gravado aqui."""

    book_id: str
    pasta: Path  # a pasta do perfil (voz + velocidade) escolhida
    perfil: str  # o nome dela, que descreve voz e velocidade
    capitulos: list[int] = field(default_factory=list)  # indices, ordenados


def livros_com_mp3(*, raiz: Path | None = None) -> list[LivroNoCache]:
    """Varre o cache e devolve os livros que ja tem MP3 pronto.

    Existe porque a tela Exportar **precisa funcionar com a biblioteca dele
    fora do ar**. Os MP3 moram em `%LOCALAPPDATA%`, no disco da maquina; o
    acervo mora num HD externo/pasta de rede que vive desconectado. Exigir o
    livro-fonte aberto pra listar o MP3 dele inverteria o proposito da coisa —
    o export existe justamente pra sobreviver ao sumico da fonte.

    Um livro pode ter mais de um perfil (ele trocou de voz ou de velocidade).
    Escolhemos o que tem MAIS capitulos prontos: e o que ele vinha ouvindo.
    """
    base = raiz if raiz is not None else paths.dir_cache_audio()
    saida: list[LivroNoCache] = []
    if not base.is_dir():
        return saida

    for pasta_livro in sorted(base.iterdir()):
        # O nome da pasta e o `book_id`. Qualquer outra coisa ali dentro nao e
        # nossa — nao adivinhar, so ignorar.
        if not pasta_livro.is_dir() or not _BOOK_ID.fullmatch(pasta_livro.name):
            continue

        melhor: LivroNoCache | None = None
        for perfil in sorted(pasta_livro.iterdir()):
            if not perfil.is_dir():
                continue
            caps = sorted(_indices_de_mp3(perfil))
            if caps and (melhor is None or len(caps) > len(melhor.capitulos)):
                melhor = LivroNoCache(pasta_livro.name, perfil, perfil.name, caps)
        if melhor is not None:
            saida.append(melhor)
    return saida


def _indices_de_mp3(perfil: Path) -> Iterator[int]:
    for mp3 in perfil.glob("cap*.mp3"):
        # `cap0007.mp3` -> 7. Nome fora do padrao e ignorado em vez de
        # explodir: a pasta e do usuario e ele pode ter largado coisa ali.
        try:
            yield int(mp3.stem[3:])
        except ValueError:
            log.debug("ignorando arquivo com nome inesperado no cache: %s", mp3)


def limpar_livro(book_id: str, *, raiz: Path | None = None) -> int:
    """Apaga TODO o audio de um livro (todas as vozes). Devolve bytes liberados.

    Seguro por natureza: audio e regeneravel. E o botao "liberar espaco" da UI.

    Mas "regeneravel" so vale se o `rmtree` cair mesmo na pasta de UM livro.
    Como isto e um botao da UI (M6), o `book_id` vira parametro de requisicao —
    e `".."` apagaria o cache inteiro, `"../parse"` levaria junto o cache de
    parse, que para livro OCRado e a **unica** copia do texto. Todo `book_id`
    real e o SHA-256 do `library/scanner.py`, entao exigir exatamente isso nao
    custa nada e transforma a garantia de "nenhum chamador faz besteira" em
    "a funcao nao deixa".
    """
    if not _BOOK_ID.fullmatch(book_id or ""):
        log.warning("limpar_livro ignorado: book_id invalido (%r)", book_id)
        return 0
    base = (raiz if raiz is not None else paths.dir_cache_audio()) / book_id
    if not base.exists():
        return 0
    tamanho = sum(p.stat().st_size for p in base.rglob("*") if p.is_file())
    shutil.rmtree(base, ignore_errors=True)
    return tamanho
