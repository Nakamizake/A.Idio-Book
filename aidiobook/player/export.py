"""Os MP3 que ele mandou **guardar** — a pasta que o programa nunca poda.

## Por que isto e uma pasta separada do cache, e nao um "marcador" nele

O cache de audio (`cache/audio`) e descartavel por definicao: a poda por
`limite_gb` derruba o mais antigo quando o teto estoura, e isso agora roda
**sozinho com o app aberto**. Um MP3 que ele guardou pra ouvir no celular nao
pode participar dessa disputa.

Daria pra marcar o arquivo dentro do cache e ensinar a poda a pular o marcado.
Nao vale: o marcador seria mais um estado a manter em sincronia, e a poda
passaria a poder errar de um jeito silencioso e irreversivel. Mover pra outra
arvore resolve por construcao — `podar()` varre `cache/audio` e esta pasta nao
esta la dentro. Quem le o codigo da poda nao precisa nem saber que isto existe.

## Por que os nomes sao pra humano, e nao `cap0003.mp3`

O destino declarado disto e o celular e o carro. `cap0003.mp3` num player de
MP3 e indistinguivel de qualquer outro livro; `04 - O Prologo.mp3` dentro de
`Os Capelinos/` e navegavel sem este programa — que e o ponto inteiro.

O preco e precisar de um caminho de volta: o app tem que saber que aquele
arquivo bonito e o capitulo 3 daquele `book_id`. Vem do `livro.json` ao lado.
E um arquivo pequeno e legivel; se ele apagar, perde-se o vinculo (a tela para
de mostrar "ja guardado") mas **nao** o audio, que continua tocando em qualquer
lugar. Essa era a assimetria desejada: o formato do disco e mais importante que
a nossa contabilidade.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from aidiobook import paths

log = logging.getLogger(__name__)

INDICE = "livro.json"

# `book_id` = SHA-256 hex do `library/scanner.py`. Mesma checagem de
# `audiocache.limpar_livro`, pelo mesmo motivo: isto vira parametro de
# requisicao na UI e `".."` nao pode virar caminho.
_BOOK_ID = re.compile(r"[0-9a-f]{64}")

# Proibidos em nome de arquivo no Windows, mais os de controle. A lista e do
# Windows mesmo rodando em Linux (restricao no. 5): o arquivo pode ser gerado
# aqui e aberto la, e um nome que so o Linux aceita viraria uma surpresa no
# unico lugar onde ele vai usar isto de verdade.
_PROIBIDOS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVADOS = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)
MAX_NOME = 80  # deixa folga pro caminho todo em `%LOCALAPPDATA%`


def raiz() -> Path:
    return paths.dir_export()


def sanear(nome: str, *, padrao: str = "sem titulo") -> str:
    """Titulo de livro/capitulo -> nome de arquivo que o Windows aceita.

    Acento fica: `NTFS` guarda UTF-16 e ele le portugues. Some so o que o
    sistema recusa de verdade.
    """
    limpo = _PROIBIDOS.sub("", nome or "").strip()
    limpo = re.sub(r"\s+", " ", limpo)[:MAX_NOME]
    # O Windows corta ponto e espaco do fim sozinho, e ai o nome que gravamos
    # deixa de ser o nome que existe — o vinculo do indice quebraria.
    limpo = limpo.rstrip(". ")
    if not limpo or limpo.upper().split(".")[0] in _RESERVADOS:
        return padrao
    return limpo


# --------------------------------------------------------------------------- #
#  O indice de uma pasta de livro
# --------------------------------------------------------------------------- #
@dataclass
class LivroGuardado:
    book_id: str
    titulo: str
    pasta: Path
    # idx do capitulo -> nome do arquivo. Ordenado por idx na leitura.
    capitulos: dict[int, str] = field(default_factory=dict)

    def caminho(self, idx: int) -> Path | None:
        nome = self.capitulos.get(idx)
        return self.pasta / nome if nome else None


def _ler_indice(pasta: Path) -> LivroGuardado | None:
    alvo = pasta / INDICE
    try:
        dados = json.loads(alvo.read_text(encoding="utf-8"))
        book_id = str(dados["book_id"])
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
        # Pasta que ele criou na mao, ou indice corrompido. Ignorar e melhor do
        # que explodir: a pasta e dele e pode ter qualquer coisa.
        return None
    if not _BOOK_ID.fullmatch(book_id):
        return None

    caps: dict[int, str] = {}
    for chave, nome in (dados.get("capitulos") or {}).items():
        try:
            idx = int(chave)
        except (TypeError, ValueError):
            continue
        # So entra o que EXISTE: ele pode ter apagado o MP3 pelo Explorer, e a
        # tela oferecer "ouvir" um arquivo que sumiu seria pior que nao listar.
        #
        # Mas o silencio aqui ja custou uma investigacao: em 2026-09-27 a tela
        # dele mostrou "nada guardado ainda" com 48 MB no disco e o indice
        # inteiro, e nao houve como reproduzir. Se `is_file()` disser NAO pra um
        # nome que o indice tem, isso e anormal — some um livro da tela sem uma
        # linha em lugar nenhum. Agora fica no log.
        if not isinstance(nome, str):
            continue
        if (pasta / nome).is_file():
            caps[idx] = nome
        else:
            log.warning(
                "o indice de %s aponta pro capitulo %d em %r e o arquivo nao esta la",
                pasta.name, idx, nome,
            )
    return LivroGuardado(book_id, str(dados.get("titulo") or ""), pasta, caps)


def _gravar_indice(livro: LivroGuardado) -> None:
    dados = {
        "book_id": livro.book_id,
        "titulo": livro.titulo,
        "capitulos": {str(k): v for k, v in sorted(livro.capitulos.items())},
        "_leia": (
            "Este arquivo so liga os MP3 desta pasta ao livro de origem. "
            "Apagar nao estraga os MP3 — eles tocam em qualquer aparelho."
        ),
    }
    alvo = livro.pasta / INDICE
    tmp = alvo.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(dados, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(alvo)


def listar() -> list[LivroGuardado]:
    """Os livros com pelo menos um capitulo guardado, por titulo."""
    base = raiz()
    saida = []
    if not base.is_dir():
        return saida
    for pasta in sorted(base.iterdir()):
        if not pasta.is_dir():
            continue
        livro = _ler_indice(pasta)
        if livro is not None and livro.capitulos:
            saida.append(livro)
    saida.sort(key=lambda lv: lv.titulo.casefold())
    return saida


def por_id(book_id: str) -> LivroGuardado | None:
    for livro in listar():
        if livro.book_id == book_id:
            return livro
    return None


def caminho_guardado(book_id: str, idx: int) -> Path | None:
    """O MP3 guardado deste capitulo, se houver. Nunca aceita caminho de fora.

    Existe pra `/api/mp3/...` cair aqui quando a poda ja levou a copia do
    cache: sem isso, guardar um capitulo e depois estourar o teto faria o
    proprio app perder a previa de um arquivo que ele ainda tem no disco.
    """
    if not _BOOK_ID.fullmatch(book_id or "") or idx < 0:
        return None
    livro = por_id(book_id)
    if livro is None:
        return None
    p = livro.caminho(idx)
    return p if p is not None and p.is_file() else None


# --------------------------------------------------------------------------- #
#  Guardar e apagar
# --------------------------------------------------------------------------- #
def _pasta_do_livro(book_id: str, titulo: str) -> Path:
    """Acha a pasta deste livro ou escolhe um nome livre pra ela."""
    existente = por_id(book_id)
    if existente is not None:
        return existente.pasta

    base = raiz()
    base.mkdir(parents=True, exist_ok=True)
    nome = sanear(titulo, padrao=f"Livro {book_id[:8]}")
    alvo = base / nome
    # Dois livros diferentes com o mesmo titulo (ou com titulos que saneiam pro
    # mesmo nome) nao podem cair na mesma pasta — o indice de um sobrescreveria
    # o do outro e um deles perderia o vinculo com seus arquivos.
    if not alvo.exists():
        return alvo
    ocupante = _ler_indice(alvo)
    if ocupante is not None and ocupante.book_id == book_id:
        # A pasta e deste livro mesmo: `por_id` nao a achou so porque ela esta
        # sem capitulo nenhum no momento (ele apagou todos pelo Explorer).
        return alvo
    return base / f"{nome} ({book_id[:8]})"


def guardar(
    origem: Path,
    *,
    book_id: str,
    titulo_livro: str,
    idx: int,
    titulo_capitulo: str = "",
) -> Path:
    """Copia um MP3 do cache pra ca, com nome de gente. Devolve o destino.

    **Copia e nao move.** Mover seria mais barato em disco, mas tiraria o
    capitulo de baixo do player: quem toca le do cache, e o arquivo sumir do
    lugar esperado no meio da leitura e o tipo de coisa que so aparece em
    producao. A duplicata dura ate a proxima poda, que e quem existe pra
    resolver espaco.
    """
    if not _BOOK_ID.fullmatch(book_id or ""):
        raise ValueError("book_id invalido")
    if idx < 0:
        raise ValueError("capitulo invalido")
    if not origem.is_file():
        raise FileNotFoundError(origem)

    pasta = _pasta_do_livro(book_id, titulo_livro)
    pasta.mkdir(parents=True, exist_ok=True)
    livro = _ler_indice(pasta) or LivroGuardado(book_id, titulo_livro, pasta)

    miolo = sanear(titulo_capitulo, padrao="") if titulo_capitulo else ""
    nome = f"{idx + 1:02d} - {miolo}.mp3" if miolo else f"{idx + 1:02d}.mp3"
    destino = pasta / nome

    # `.tmp` + `replace`: guardar um capitulo de 45 MB e uma copia demorada, e
    # uma queda no meio deixaria um MP3 truncado com nome de arquivo bom — que
    # e pior do que nao ter, porque parece pronto.
    tmp = destino.with_suffix(".mp3.tmp")
    shutil.copyfile(origem, tmp)
    tmp.replace(destino)

    # Um capitulo pode ter sido guardado antes com outro titulo (o livro nao
    # estava aberto e nao havia titulo de capitulo). Some com o arquivo velho.
    anterior = livro.capitulos.get(idx)
    if anterior and anterior != nome:
        _apagar_arquivo(pasta / anterior)

    livro.capitulos[idx] = nome
    livro.titulo = titulo_livro or livro.titulo
    _gravar_indice(livro)
    log.info("guardado: %s", destino)
    return destino


def _apagar_arquivo(p: Path) -> int:
    try:
        tamanho = p.stat().st_size
        p.unlink()
        return tamanho
    except OSError as exc:
        log.warning("nao consegui apagar %s: %s", p, exc)
        return 0


def apagar(book_id: str, idx: int) -> int:
    """Apaga UM capitulo guardado. Devolve os bytes liberados.

    A pasta do livro some junto quando fica sem capitulo nenhum — deixar pasta
    vazia com um `livro.json` orfao contraria o proposito de ele conseguir
    abrir isto no Explorer e entender o que tem ali.
    """
    livro = por_id(book_id)
    if livro is None:
        return 0
    alvo = livro.caminho(idx)
    if alvo is None:
        return 0

    liberado = _apagar_arquivo(alvo)
    livro.capitulos.pop(idx, None)
    if livro.capitulos:
        _gravar_indice(livro)
    else:
        shutil.rmtree(livro.pasta, ignore_errors=True)
    return liberado


def bytes_em_disco() -> int:
    base = raiz()
    if not base.is_dir():
        return 0
    return sum(p.stat().st_size for p in base.rglob("*") if p.is_file())
