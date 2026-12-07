"""O coracao: um stream de audio so, um ring, uma maquina de estados.

## A diferenca de fundo para a LucyChan

`lucy/audio/playback.py` abre **um `OutputStream` por fala**. Numa assistente
que responde uma frase de cada vez, isso e invisivel. Num audiobook de 10 h sao
24 mil aberturas de dispositivo, e cada uma e um clique audivel. Aqui o stream e
**um so, persistente**, e o callback nunca faz nada alem de drenar o ring.

## As tres regras do callback, e o preco de furar cada uma

1. **Nunca sintetiza.** Sintetizar leva ~300 ms; o callback tem ~100 ms.
2. **Nunca bloqueia.** Ele so encosta no lock do ring, que ninguem segura por
   mais que umas dezenas de microssegundos.
3. **Nunca levanta excecao.** Excecao dentro do callback do PortAudio derruba o
   stream inteiro — o livro para de tocar por causa de uma frase. Em underrun,
   zeros e segue; jamais `CallbackStop`.

## Por que a posicao vem do callback

O ring guarda 30 s de audio adiantado. Se a UI perguntasse ao feeder onde ele
esta, o texto destacado correria 30 s na frente do alto-falante — e a pessoa
leria uma coisa enquanto ouve outra. `RingBuffer.ord_saindo` e o que o
dispositivo esta tocando **agora**, e e dele que sai tudo o que a UI mostra.

## Por que "proxima frase" nao usa o cursor do feeder

Mesmo motivo. `n` tem que pular a frase que ele **esta ouvindo**, nao a que o
feeder esta preparando 30 s adiante. Dai `_indice_audivel()`.

## A geracao

Todo salto (frase, capitulo, `ord`, velocidade) esvazia o ring e **vira a
geracao**. Um bloco que ja estava sintetizado quando o salto aconteceu chega
depois e e recusado sozinho — sem isso da pra ouvir a frase antiga tocando
depois do pulo, que e o defeito classico deste tipo de player.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Protocol, runtime_checkable

import numpy as np

from aidiobook.player.position import Position, Trilha
from aidiobook.player.ringbuffer import Bloco, RingBuffer
from aidiobook.player.saida_do_sistema import id_da_saida_padrao
from aidiobook.settings import VELOCIDADES
from aidiobook.tts.base import TTSIndisponivel, silencio

if TYPE_CHECKING:  # pragma: no cover - so anotacao
    from collections.abc import Callable
    from pathlib import Path

    from aidiobook.ingest.base import Document
    from aidiobook.player.audiocache import CacheDeAudio
    from aidiobook.player.prerender import Renderizador
    from aidiobook.settings import Config

    FabricaDeCache = Callable[[], CacheDeAudio]

log = logging.getLogger(__name__)

# Tamanho do bloco do callback. 100 ms e "generoso" no sentido do §4 do PLANO:
# o processo roda em prioridade abaixo do normal, entao o custo de um bloco
# grande (latencia de resposta ao pause) e barato perto do beneficio (nao
# estourar o deadline quando o Windows escalona alguma outra coisa).
BLOCO_MS = 100

# Depois disto pausado, o dispositivo e fechado pra liberar a placa de som.
# Retomar reabre — e ai a latencia de abertura (~100 ms) e aceitavel, porque ele
# ja saiu e voltou.
FECHAR_APOS_PAUSA_S = 30.0

CADENCIA_VIGIA_S = 0.25

# Quanto audio o ring tem que ter antes de o dispositivo abrir, e por quanto
# tempo esperar por isso. Sem essa espera, o `OutputStream` comeca a puxar no
# mesmo instante em que a PRIMEIRA frase entra no engine, e a contagem de
# underrun abre com uma dezena deles — barulho num numero que so vale a pena se
# ele significar "houve buraco no meio da leitura". O teto existe porque um
# engine lento (ou uma primeira frase que falha) nao pode travar o play.
PREBUFFER_S = 1.5
PREBUFFER_TIMEOUT_S = 3.0

# Quanto o feeder espera por espaco no ring antes de reconferir se houve seek.
ESPERA_RING_S = 0.25

# De quanto em quanto tempo o log pode repetir "o audio engasgou". Underrun vem
# em rajada (um buraco de 1 s sao dezenas), entao o interessante e "houve
# buraco neste minuto", nao cada bloco faltante — uma linha por bloco afogaria
# o arquivo do mesmo jeito que o aviso do fonemizador afogava.
AVISO_UNDERRUN_S = 30.0


class Estado(Enum):
    """`IDLE -> LOADING -> PLAYING <-> PAUSED -> STOPPED`, com `SEEKING` como
    transicao (§4 do PLANO). `SEEKING` dura microssegundos e existe pra que a UI
    tenha o que mostrar em vez de piscar o estado anterior."""

    IDLE = "parado"
    LOADING = "carregando"
    PLAYING = "tocando"
    PAUSED = "pausado"
    SEEKING = "pulando"
    STOPPED = "fim"


# --------------------------------------------------------------------------- #
#  Dispositivo de saida
# --------------------------------------------------------------------------- #
@runtime_checkable
class Dispositivo(Protocol):
    """Para onde o audio vai. Abstrato por causa do teste, nao por elegancia.

    A regra do projeto e que o player seja testavel headless (`pyproject.toml`
    marca `hardware` justamente pro que nao e). Com o dispositivo atras de um
    Protocol, tudo o que importa — ordem das frases, seek nao vazando, pause
    nao fechando o stream — se verifica sem alto-falante nenhum.
    """

    def abrir(self, *, sample_rate: int, blocksize: int, callback: Callable) -> None: ...

    def fechar(self) -> None: ...

    @property
    def aberto(self) -> bool: ...


class DispositivoSounddevice:
    """`sounddevice.OutputStream` unico e persistente.

    Com `nome="default"` (o padrao) ele **segue a saida do sistema**: trocar o
    fone pelo alto-falante no Windows passa o livro pro alto-falante em ~1,5 s,
    sem reabrir o livro. O PortAudio decide o "padrao" uma vez so, no
    `Pa_Initialize`, e guarda o indice do dispositivo — por isso nao basta
    reabrir o stream: e preciso reiniciar o PortAudio pra ele reler a lista.
    O ring nao e tocado na troca, entao a leitura segue da mesma frase; o que se
    perde e o pedaco que ja estava no buffer da placa antiga (uma fracao de
    segundo).

    Com um nome de dispositivo fixo nada disso roda: quem escolheu um
    dispositivo quer aquele.
    """

    VIGIAR_PADRAO_S = 1.5

    def __init__(
        self,
        *,
        nome: str = "default",
        latencia: str = "high",
        padrao_do_sistema: Callable[[], str | None] | None = None,
    ) -> None:
        self._nome = nome
        self._latencia = latencia
        self._stream = None
        self._callback: Callable | None = None
        self._formato: tuple[int, int] | None = None  # (sample_rate, blocksize)
        self._lock = threading.RLock()
        self._padrao = padrao_do_sistema or id_da_saida_padrao
        self._quer_aberto = False
        self._vigia: threading.Thread | None = None
        self._parar_vigia = threading.Event()

    @property
    def aberto(self) -> bool:
        return self._stream is not None

    @property
    def segue_o_sistema(self) -> bool:
        return self._nome in ("", "default")

    def abrir(self, *, sample_rate: int, blocksize: int, callback: Callable) -> None:
        with self._lock:
            if self._stream is not None:
                return
            self._callback = callback
            self._formato = (sample_rate, blocksize)
            self._quer_aberto = True
            if self.segue_o_sistema:
                _portaudio_em_dia(self._padrao())
            self._criar_stream()
        if self.segue_o_sistema:
            self._ligar_vigia()

    def _criar_stream(self) -> None:
        import sounddevice as sd

        sample_rate, blocksize = self._formato  # type: ignore[misc]
        stream = sd.OutputStream(
            samplerate=sample_rate,
            channels=1,
            dtype="float32",
            blocksize=blocksize,
            latency=self._latencia,
            device=None if self.segue_o_sistema else self._nome,
            callback=self._pulo,
        )
        stream.start()
        self._stream = stream

    def _pulo(self, outdata, frames, tempo, status) -> None:
        # Assinatura fixa do PortAudio. O try/except e a regra no. 3 do topo do
        # modulo em codigo: qualquer excecao aqui mataria o stream, e o preco de
        # engolir e 100 ms de silencio contra o livro inteiro parar.
        try:
            outdata[:, 0] = self._callback(frames)  # type: ignore[misc]
        except Exception:
            log.exception("erro no callback de audio — enchendo de silencio")
            outdata.fill(0.0)

    # -- seguir a saida do sistema ----------------------------------------- #
    def _ligar_vigia(self) -> None:
        with self._lock:
            if self._vigia is not None and self._vigia.is_alive():
                return
            self._parar_vigia.clear()
            self._vigia = threading.Thread(
                target=self._vigiar_padrao, name="saida-do-sistema", daemon=True
            )
            self._vigia.start()

    def _vigiar_padrao(self) -> None:
        while not self._parar_vigia.wait(self.VIGIAR_PADRAO_S):
            self.conferir_padrao()

    def conferir_padrao(self) -> bool:
        """Reabre na saida padrao se ela trocou. Devolve se reabriu.

        Chamada pela thread vigia; publica pro teste nao precisar de relogio.
        Tambem e o que tenta de novo quando a reabertura anterior falhou (a
        saida nova ainda nao estava pronta): `_quer_aberto` diz que o player
        ainda quer som, mesmo com o stream caido.
        """
        if not self.segue_o_sistema:
            return False
        agora = self._padrao()
        with self._lock:
            if not self._quer_aberto:
                return False
            if agora is None or (agora == _pa_conhece and self._stream is not None):
                return False
            log.info("a saida de audio padrao do sistema mudou — passando o livro pra ela")
            stream, self._stream = self._stream, None
            _fechar_stream(stream)
            try:
                _portaudio_em_dia(agora)
                self._criar_stream()
            except Exception:  # noqa: BLE001 - tenta de novo na proxima volta
                log.exception("nao consegui abrir a nova saida de audio; tento de novo")
                return False
            return True

    def fechar(self) -> None:
        with self._lock:
            self._quer_aberto = False
            self._parar_vigia.set()
            stream, self._stream = self._stream, None
        _fechar_stream(stream)


# O PortAudio e global no processo: o que ele conhece vale pra todo stream.
_PA_LOCK = threading.Lock()
_pa_conhece: str | None = None  # a saida padrao na ultima reinicializacao NOSSA
_pa_reiniciado = False


def _portaudio_em_dia(agora: str | None) -> None:
    """Reinicia o PortAudio se a saida padrao mudou desde a ultima vez.

    Na primeira abertura reinicia sempre: o `import sounddevice` inicializou la
    no boot do app, e o padrao pode ter mudado entre o boot e o primeiro play.
    So pode ser chamada sem stream aberto — `Pa_Terminate` derruba todos, e o
    player tem um so, fechado antes de chamar isto.
    """
    global _pa_conhece, _pa_reiniciado
    import sounddevice as sd

    with _PA_LOCK:
        if agora is None or (_pa_reiniciado and agora == _pa_conhece):
            return
        sd._terminate()
        sd._initialize()
        _pa_conhece, _pa_reiniciado = agora, True


def _fechar_stream(stream) -> None:
    if stream is None:
        return
    try:
        stream.stop()
        stream.close()
    except Exception:  # noqa: BLE001 - fechar dispositivo nunca derruba nada
        log.exception("falha ao fechar o dispositivo de audio")


class DispositivoNulo:
    """Toca no vazio. Serve a dois usos, e os dois sao legitimos.

    - **Teste headless:** com `automatico=False` quem puxa e o teste, chamando
      `bombear(n)`. Deterministico, sem thread, sem placa de som.
    - **`play --mudo`:** com `automatico=True` uma thread puxa no ritmo do
      relogio. E como se mede o pipeline (RTF, underrun, throttle) numa maquina
      sem audio — ou como se roda o livro inteiro pra encher o cache.
    """

    def __init__(self, *, automatico: bool = True, fator: float = 1.0) -> None:
        self.automatico = automatico
        self.fator = max(0.01, fator)
        self._callback: Callable | None = None
        self._parar = threading.Event()
        self._thread: threading.Thread | None = None
        self._aberto = False
        self.amostras = 0

    @property
    def aberto(self) -> bool:
        return self._aberto

    def abrir(self, *, sample_rate: int, blocksize: int, callback: Callable) -> None:
        if self._aberto:
            return
        self._callback = callback
        self._aberto = True
        self._parar.clear()
        if not self.automatico:
            return
        periodo = blocksize / sample_rate / self.fator

        def girar() -> None:
            while not self._parar.wait(periodo):
                self.bombear(blocksize)

        self._thread = threading.Thread(target=girar, name="saida-nula", daemon=True)
        self._thread.start()

    def bombear(self, n: int) -> np.ndarray:
        """Puxa `n` amostras como o dispositivo real puxaria."""
        if self._callback is None:
            return np.zeros(n, dtype=np.float32)
        dados = self._callback(n)
        self.amostras += len(dados)
        return dados

    def fechar(self) -> None:
        self._parar.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None
        self._aberto = False


# --------------------------------------------------------------------------- #
#  O que a UI ve
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Agora:
    """Retrato do player num instante. Tudo o que a UI (M6) precisa mostrar."""

    estado: Estado
    indice: int
    pos: Position
    texto: str
    idioma: str
    capitulo: int  # 0-based, como `Chapter.idx`
    titulo_capitulo: str
    percentual: float
    percentual_capitulo: float
    segundos_ouvidos: float  # tempo de escuta desta sessao, nao posicao no livro
    ring_segundos: float
    underruns: int
    velocidade: float

    @property
    def capitulo_humano(self) -> int:
        """1-based, que e como ele conta capitulo (e como `--cap` recebe)."""
        return self.capitulo + 1


# --------------------------------------------------------------------------- #
#  Player
# --------------------------------------------------------------------------- #
class Player:
    """Toca um livro. Threads: feeder, vigia, o worker do pre-render e o
    callback do dispositivo — todas coordenadas por `_lock` (RLock) e `Event`,
    no idioma da LucyChan. `asyncio` nao entra aqui; ele fica no FastAPI (M6).
    """

    def __init__(
        self,
        doc: Document,
        cfg: Config,
        trilha: Trilha,
        renderizador: Renderizador,
        fabrica_cache: FabricaDeCache,
        *,
        dispositivo: Dispositivo | None = None,
        velocidade: float = 1.0,
    ) -> None:
        self.doc = doc
        self.cfg = cfg
        self.trilha = trilha
        self.sample_rate = renderizador.cache.sample_rate
        self._render = renderizador
        self._fabrica_cache = fabrica_cache
        self._velocidade = float(velocidade)

        self._dispositivo = dispositivo or DispositivoSounddevice(
            nome=cfg.voz.playback.dispositivo_saida,
            latencia=cfg.desempenho.audio.latencia,
        )
        self._volume = float(cfg.voz.playback.volume)
        self.blocksize = max(64, int(self.sample_rate * BLOCO_MS / 1000))

        self._ring = RingBuffer(self.sample_rate * max(1, cfg.desempenho.audio.ring_segundos))
        self._lock = threading.RLock()
        self._estado = Estado.IDLE
        self._indice = 0
        self._geracao = self._ring.geracao
        self._pausado = threading.Event()
        self._parar = threading.Event()
        self._acordar = threading.Event()
        self._pausado_desde = 0.0
        # Copia o VALOR, nao o cfg inteiro: a tela de Ajustes empurra o novo
        # por `ajustar_retomada` sem remontar o livro (ver runtime).
        self._retomada = cfg.app.retomada
        self._feeder: threading.Thread | None = None
        self._vigia: threading.Thread | None = None

        # Preenchido quando o TTS fica indisponivel no meio (modelo sumiu). Nao
        # e "pulei uma frase": e "nao da pra falar", e a CLI/UI mostram isto em
        # vez de um livro que toca em silencio.
        self.erro = ""
        self._titulos = {c.idx: c.title for c in doc.chapters}

        # Underrun ja era CONTADO (o painel do `play` mostra) — mas so contado.
        # Ver `_relatar_underruns`.
        self._underruns_relatados = 0
        self._ultimo_relato = 0.0

    # -- estado ------------------------------------------------------------- #
    @property
    def estado(self) -> Estado:
        with self._lock:
            return self._estado

    @property
    def velocidade(self) -> float:
        return self._velocidade

    @property
    def prerender(self) -> Renderizador:
        return self._render

    def _indice_audivel(self) -> int:
        """Onde o ALTO-FALANTE esta — nao onde o feeder esta.

        Antes da primeira amostra sair (ou logo depois de um seek) o ring ainda
        nao tem `ord_saindo`. Ai a resposta certa e a frase na FRENTE da fila —
        a proxima a tocar. Cair direto no cursor do feeder so vale quando os
        dois coincidem, e com o cache quente eles nao coincidem: o feeder enche
        o ring inteiro antes da primeira amostra sair, e o destaque abriria na
        ultima frase do capitulo (ver `ringbuffer.ord_na_frente`).
        """
        o = self._ring.ord_saindo
        if o is None:
            o = self._ring.ord_na_frente
        if o is not None:
            i = self.trilha.indice_de_ord(o)
            if i is not None:
                return i
        with self._lock:
            # Preso na faixa: o cursor do feeder chega a `len(trilha)` quando
            # ele termina o livro, e isso e um cursor valido pra ele e um
            # indice invalido pra todo mundo que quer a frase de la.
            return max(0, min(self._indice, len(self.trilha) - 1))

    def agora(self) -> Agora:
        i = self._indice_audivel()
        etapa = self.trilha[i] if not self.trilha.vazia else None
        with self._lock:
            estado = self._estado
        return Agora(
            estado=estado,
            indice=i,
            pos=etapa.pos if etapa else Position(0, 0, 0, 0),
            texto=etapa.frase.text if etapa else "",
            idioma=etapa.frase.lang if etapa else "",
            capitulo=etapa.capitulo if etapa else 0,
            titulo_capitulo=self._titulos.get(etapa.capitulo, "") if etapa else "",
            percentual=self.trilha.percentual(i),
            percentual_capitulo=self.trilha.percentual_no_capitulo(i),
            segundos_ouvidos=self._ring.amostras_tocadas / self.sample_rate,
            ring_segundos=self._ring.segundos(self.sample_rate),
            underruns=self._ring.underruns,
            velocidade=self._velocidade,
        )

    # -- controle ----------------------------------------------------------- #
    def tocar(self, *, de_ord: int | None = None, de_indice: int | None = None) -> None:
        """Comeca (ou recomeca) a tocar. Idempotente enquanto ja esta tocando."""
        if self.trilha.vazia:
            raise ValueError("este livro nao tem nada narravel")

        with self._lock:
            if de_indice is not None:
                self._indice = max(0, min(de_indice, len(self.trilha) - 1))
            elif de_ord is not None:
                self._indice = self.trilha.indice_mais_proximo(de_ord)
            if self._estado in (Estado.PLAYING, Estado.LOADING):
                return
            self._estado = Estado.LOADING
            self.erro = ""
            self._parar.clear()
            self._pausado.clear()
            self._ring.reabrir()
            self._geracao = self._ring.limpar()
            self._render.acompanhar(self._indice)

        self._render.iniciar(self._indice)
        self._iniciar_threads()
        self._esperar_prebuffer()
        self._abrir_dispositivo()

    def pausar(self) -> None:
        """Pausa sem fechar o stream: retomar e instantaneo.

        O feeder nao e avisado e nao precisa ser — o ring para de ser drenado,
        enche, e ele bloqueia sozinho em `por()`. Um mecanismo a menos pra
        sincronizar.
        """
        with self._lock:
            # LOADING conta: entre `tocar()` e a primeira amostra sair ha ate
            # uma volta do vigia (250 ms), e apertar pause nessa janela tem que
            # funcionar — do contrario o botao "nao faz nada" logo depois do
            # play, que e justamente quando ele mais e apertado.
            if self._estado not in (Estado.PLAYING, Estado.LOADING):
                return
            self._estado = Estado.PAUSED
            self._pausado.set()
            self._pausado_desde = time.monotonic()

    def ajustar_retomada(self, retomada) -> None:
        """Troca a politica de retomada no player VIVO.

        Existe pra que mudar isto na tela de Ajustes nao remonte o livro: o
        valor so e lido no instante do `retomar()`, entao trocar aqui vale ja
        no proximo pause sem encostar no audio em curso.
        """
        self._retomada = retomada

    def _recomecar_a_frase(self, ocioso_s: float) -> bool:
        """A pausa foi longa o bastante pra valer ouvir a frase de novo?"""
        modo = getattr(self._retomada, "modo", "continuar")
        if modo == "reiniciar":
            return True
        if modo == "depois_de":
            return ocioso_s >= float(getattr(self._retomada, "apos_s", 30))
        return False

    def retomar(self) -> None:
        with self._lock:
            if self._estado is not Estado.PAUSED:
                return
            recomecar = self._recomecar_a_frase(time.monotonic() - self._pausado_desde)

        if recomecar:
            # `_saltar` PRESERVA o estado PAUSED, entao aqui ele so escolhe por
            # onde recomecar — e `_indice_audivel()` e a frase que o ALTO-FALANTE
            # estava tocando, nao a que o feeder ja preparou 30 s adiante.
            self._saltar(self._indice_audivel())

        with self._lock:
            if self._estado is not Estado.PAUSED:
                return
            self._pausado.clear()
            # LOADING e nao PLAYING quando recomecou: o ring acabou de ser
            # esvaziado e a primeira frase tem que ser servida de novo. Dizer
            # PLAYING aqui contaria a latencia como engasgo e sujaria o contador
            # de underrun, que e a licao 19 deste modulo.
            self._estado = Estado.LOADING if recomecar else Estado.PLAYING
        self._abrir_dispositivo()  # pode ter sido fechado pelo vigia
        self._acordar.set()

    def alternar_pausa(self) -> None:
        """O botao "Tocar/Pausar" da UI. Comeca quando ainda nao comecou.

        O ramo IDLE/STOPPED nao e detalhe: e o unico caminho pelo qual a janela
        consegue dar play. `abrir_arquivo()` monta o player e **nao** toca (ela
        diz isso na propria docstring), entao o player nasce em IDLE; sem este
        ramo, `alternar` caia em `pausar()`, que ignora quem nao esta tocando —
        e o botao ficava sem efeito para sempre, em silencio.

        Passou despercebido porque todo teste do M5 e o `main.py play` chamam
        `tocar()` antes: o unico caminho que nunca chamava era o do usuario.
        """
        estado = self.estado
        if estado is Estado.PAUSED:
            self.retomar()
        elif estado in (Estado.PLAYING, Estado.LOADING, Estado.SEEKING):
            self.pausar()
        else:
            # IDLE (nunca comecou) e STOPPED (acabou o livro, ou `parar()`).
            # Nos dois, "Tocar" quer dizer tocar — e `tocar()` reabre o ring e
            # o dispositivo que o `parar()` fechou.
            self.tocar()

    def parar(self) -> None:
        """Para de tocar e libera o dispositivo. O objeto continua utilizavel."""
        with self._lock:
            self._estado = Estado.STOPPED
        self._parar.set()
        self._pausado.clear()
        self._acordar.set()
        self._ring.fechar()
        for t in (self._feeder, self._vigia):
            if t is not None:
                t.join(timeout=2.0)
        self._feeder = self._vigia = None
        self._dispositivo.fechar()

    def fechar(self) -> None:
        """Para tudo e solta modelos e arquivos. Idempotente."""
        self.parar()
        self._render.fechar()

    def __enter__(self) -> Player:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.fechar()

    # -- navegacao ---------------------------------------------------------- #
    def _saltar(self, indice: int | None) -> None:
        if indice is None or self.trilha.vazia:
            return
        alvo = max(0, min(indice, len(self.trilha) - 1))
        with self._lock:
            # Parado, mover a leitura e so escolher POR ONDE COMECAR. Sem este
            # desvio o codigo abaixo punha o estado em LOADING sem nenhuma
            # thread rodando e sem dispositivo aberto: a tela dizia "carregando"
            # para sempre. E o que acontecia ao clicar numa frase ou trocar de
            # capitulo antes de dar play — dois cliques que a tela Leitor
            # oferece justamente antes de ele ter comecado a ouvir.
            if self._estado in (Estado.IDLE, Estado.STOPPED):
                self._indice = alvo
                # Esvaziar o ring tambem: no fim do livro ele ainda lembra a
                # ULTIMA frase que soou (`ord_saindo`), e e ela que o `agora()`
                # informa. Sem isto, clicar numa frase depois do fim — ou o
                # "Recomecar do zero" — movia o cursor e a tela continuava
                # mostrando a ultima frase do livro.
                self._geracao = self._ring.limpar()
                self._render.acompanhar(alvo)
                return
            anterior, self._estado = self._estado, Estado.SEEKING
            self._indice = alvo
            # Vira a geracao ANTES de soltar o lock: e o que faz um bloco em voo
            # (sintetizado antes deste salto) ser recusado ao chegar.
            self._geracao = self._ring.limpar()
            self._render.acompanhar(alvo)
            # Volta pra LOADING: um seek para dentro de trecho ainda nao
            # renderizado custa a latencia de sintetizar a primeira frase, e
            # isso e o preco do seek — nao um engasgo da leitura. O estado
            # certo diz isso a UI e mantem o contador de underrun honesto.
            self._estado = anterior if anterior is Estado.PAUSED else Estado.LOADING
        self._acordar.set()

    def proxima_frase(self) -> None:
        self._saltar(self._indice_audivel() + 1)

    def frase_anterior(self) -> None:
        self._saltar(self._indice_audivel() - 1)

    def proximo_capitulo(self) -> None:
        self._saltar(self.trilha.capitulo_seguinte(self._indice_audivel()))

    def capitulo_anterior(self) -> None:
        self._saltar(self.trilha.capitulo_anterior(self._indice_audivel()))

    def ir_para_ord(self, ord_: int) -> None:
        self._saltar(self.trilha.indice_mais_proximo(ord_))

    def pular(self, n: int) -> None:
        """Anda `n` frases (negativo volta). E o seek grosso da CLI."""
        self._saltar(self._indice_audivel() + n)

    # -- velocidade --------------------------------------------------------- #
    def mudar_velocidade(self, valor: float) -> float:
        """Troca a velocidade em runtime. Devolve a que ficou valendo.

        Nao recarrega modelo (`Sintetizador.velocidade` e por chamada) e nao
        reabre o stream (a taxa de amostragem nao depende da velocidade). O que
        muda e a chave do cache: o audio ja renderizado a 1,0x continua no
        disco, valido, e volta a valer se ele voltar pra 1,0x.

        O que se perde e o que estava no ring — 30 s renderizados na velocidade
        velha, que seriam ouvidos no ritmo errado depois da troca.
        """
        alvo = _velocidade_mais_proxima(valor)
        if abs(alvo - self._velocidade) < 1e-6:
            return self._velocidade
        indice = self._indice_audivel()
        self._render.mudar_velocidade(alvo, self._fabrica_cache)
        with self._lock:
            self._velocidade = alvo
            self._indice = indice
            self._geracao = self._ring.limpar()
            self._render.acompanhar(indice)
        self._acordar.set()
        return alvo

    def acelerar(self, passos: int = 1) -> float:
        """Anda `passos` degraus na escala de velocidades (negativo desacelera)."""
        i = min(range(len(VELOCIDADES)), key=lambda k: abs(VELOCIDADES[k] - self._velocidade))
        return self.mudar_velocidade(VELOCIDADES[max(0, min(i + passos, len(VELOCIDADES) - 1))])

    # -- dispositivo -------------------------------------------------------- #
    def _esperar_prebuffer(self) -> None:
        """Segura o play ate haver audio suficiente — no maximo alguns segundos.

        E o que o estado `LOADING` significa na pratica. Sai antes da hora se o
        livro acabar (capitulo de tres frases) ou se o feeder parar.
        """
        alvo = int(self.sample_rate * PREBUFFER_S)
        limite = time.monotonic() + PREBUFFER_TIMEOUT_S
        while time.monotonic() < limite:
            if self._parar.is_set() or self._ring.fim or self._ring.amostras >= alvo:
                return
            time.sleep(0.02)

    def _abrir_dispositivo(self) -> None:
        if self._dispositivo.aberto:
            return
        self._dispositivo.abrir(
            sample_rate=self.sample_rate,
            blocksize=self.blocksize,
            callback=self._preencher,
        )

    def _preencher(self, n: int) -> np.ndarray:
        """O callback. Regras 1, 2 e 3 do topo do modulo moram aqui.

        Pausado, devolve zeros **sem drenar**: o ring fica intacto, o stream
        fica aberto e retomar nao custa nada. E tambem o que faz o feeder parar
        sozinho — ele bloqueia no ring cheio.
        """
        if self._pausado.is_set():
            return np.zeros(n, dtype=np.float32)
        dados = self._ring.drenar(n, contar_underrun=self._estado is Estado.PLAYING)
        if self._volume != 1.0:
            dados *= self._volume
        return dados

    # -- threads ------------------------------------------------------------ #
    def _iniciar_threads(self) -> None:
        if self._feeder is None:
            self._feeder = threading.Thread(target=self._alimentar, name="feeder", daemon=True)
            self._feeder.start()
        if self._vigia is None:
            self._vigia = threading.Thread(target=self._vigiar, name="player-vigia", daemon=True)
            self._vigia.start()

    def _alimentar(self) -> None:
        """Pega a proxima frase, junta a pausa dela e empurra no ring.

        A pausa vai **no mesmo bloco** da frase de proposito: assim o `ord` que
        o callback reporta continua sendo o da frase enquanto o silencio dela
        toca, e a UI nao pisca pro proximo paragrafo antes da hora.
        """
        while not self._parar.is_set():
            with self._lock:
                geracao = self._geracao
                i = self._indice

            if i >= len(self.trilha):
                self._ring.marcar_fim(geracao)
                self._acordar.wait(CADENCIA_VIGIA_S)
                self._acordar.clear()
                continue

            etapa = self.trilha[i]
            try:
                audio = self._render.obter(etapa, urgente=True)
            except TTSIndisponivel as exc:
                # Modelo faltando nao e "pula a frase": e "este app nao fala".
                # Continuar produziria um livro de 10 h de silencio.
                log.error("feeder: TTS indisponivel — %s", exc)
                self.erro = str(exc)
                with self._lock:
                    self._estado = Estado.STOPPED
                self._ring.marcar_fim(geracao)
                return
            except Exception:  # noqa: BLE001 - uma frase ruim nao mata o livro
                log.exception("feeder: sintese falhou na frase %d", etapa.ord)
                audio = None

            if audio is None:
                # Frase perdida: segue a leitura. O silencio dela vai junto pra
                # que a cadencia do paragrafo nao mude — perder uma frase nao
                # deve soar como perder o ritmo.
                audio = np.zeros(0, dtype=np.float32)

            bloco = Bloco(
                ord=etapa.ord,
                audio=np.concatenate([audio, silencio(etapa.pausa_ms, self.sample_rate)]),
                geracao=geracao,
            )

            entrou = False
            while not self._parar.is_set():
                if self._ring.por(bloco, timeout=ESPERA_RING_S):
                    entrou = True
                    break
                with self._lock:
                    if geracao != self._geracao:
                        break  # houve seek: este bloco nao serve mais
                if self._ring.fechado:
                    break

            if not entrou:
                continue

            with self._lock:
                if geracao == self._geracao:
                    self._indice = i + 1
                    self._render.acompanhar(self._indice)

    def _vigiar(self) -> None:
        """Duas tarefas pequenas demais pra ter thread propria cada uma.

        1. Sair de `LOADING` quando a primeira amostra de fato saiu — e o que a
           UI usa pra tirar o "carregando".
        2. Fechar o dispositivo depois de 30 s pausado (§4 do PLANO) e declarar
           o fim quando o ring seca com o livro acabado.
        """
        while not self._parar.wait(CADENCIA_VIGIA_S):
            with self._lock:
                estado = self._estado

            if estado is Estado.LOADING:
                # `terminou` tambem sai do LOADING: um capitulo em que TODAS as
                # frases falharam nunca teria `ord_saindo` e a UI ficaria
                # "carregando" pra sempre.
                if self._ring.ord_saindo is not None:
                    with self._lock:
                        if self._estado is Estado.LOADING:
                            self._estado = Estado.PLAYING
                elif self._ring.terminou:
                    with self._lock:
                        self._estado = Estado.STOPPED

            elif estado is Estado.PAUSED:
                ocioso = time.monotonic() - self._pausado_desde
                if ocioso > FECHAR_APOS_PAUSA_S and self._dispositivo.aberto:
                    log.info("%.0f s pausado — liberando o dispositivo de audio", ocioso)
                    self._dispositivo.fechar()

            elif estado is Estado.PLAYING:
                if self._ring.terminou:
                    with self._lock:
                        self._estado = Estado.STOPPED
                    self._dispositivo.fechar()
                else:
                    self._relatar_underruns()

    def _relatar_underruns(self) -> None:
        """Poe no LOG que o audio engasgou. So contar nao bastava.

        O underrun ja era contado e ja aparecia no painel do `play` e no
        `Agora` — ou seja, so existia pra quem estivesse olhando a tela NA
        HORA. Ele esta a quilometros daqui e o `aidiobook.log` e o unico
        instrumento; quando ele diz "o app fica travado quando le", isto
        precisa estar escrito em algum lugar (relatado em 2026-09-25, e nao
        havia UMA linha sobre audio no arquivo inteiro).

        A diferenca entre "engasgou" e "nao acompanha" esta no `ring`: buraco
        com o ring cheio e disco ou dispositivo; buraco com o ring vazio e a
        sintese perdendo pro tempo real. Por isso os dois numeros saem juntos —
        sem eles a linha diria "algo deu errado", que nao ajuda ninguem.
        """
        novos = self._ring.underruns - self._underruns_relatados
        agora = time.monotonic()
        if novos <= 0 or agora - self._ultimo_relato < AVISO_UNDERRUN_S:
            return
        self._underruns_relatados = self._ring.underruns
        self._ultimo_relato = agora
        segundos = self._ring.segundos(self.sample_rate)
        log.warning(
            "o audio engasgou %d vez(es) — ring com %.1f s, sintese com %d thread(s). "
            "Ring quase vazio significa que a sintese nao esta acompanhando o tempo real.",
            novos,
            segundos,
            self.cfg.desempenho.inferencia.threads,
        )


# --------------------------------------------------------------------------- #
#  Velocidade: passos discretos
# --------------------------------------------------------------------------- #
def _velocidade_mais_proxima(valor: float) -> float:
    """Prende o valor nos passos da UI.

    Passos discretos nao sao preciosismo: cada velocidade e um bucket de cache
    de audio (§4 do PLANO), e um slider continuo geraria uma pasta de 1,7 GB por
    pixel arrastado.
    """
    return min(VELOCIDADES, key=lambda v: abs(v - float(valor)))


# --------------------------------------------------------------------------- #
#  Montagem
# --------------------------------------------------------------------------- #
def impressao_da_fala(doc: Document) -> str:
    """8 hex do TEXTO QUE VAI SER FALADO do livro inteiro.

    Entra na identidade do cache de audio junto com o `Perfil`, pelo mesmo
    motivo que o `Perfil` cobre todos os idiomas e nao so o principal (ver o
    docstring dele): **tudo o que muda o audio tem que mudar a chave**, senao o
    app serve silenciosamente o audio velho.

    O que faltava era a pronuncia. Ele cadastrou uma troca em Ajustes, reabriu o
    livro e ouviu a palavra original (2026-09-25). Metade disso era o cache de
    parse guardando o `speech` (ver `ingest/cache.refazer_fala`); a outra metade
    e esta: com o `speech` ja corrigido, o capitulo JA NARRADO continuaria
    tocando o PCM antigo, porque o endereco dele e so o `ord`.

    Uso o `speech` e nao o dicionario de pronuncia porque e o `speech` que vai
    pro TTS: assim qualquer mudanca em `normalize.py` tambem invalida o audio,
    sem ninguem precisar lembrar de subir um numero. Custa um sha256 sobre
    ~500 KB — milissegundos, uma vez por abertura.
    """
    h = hashlib.sha256()
    for cap in doc.chapters:
        for bloco in cap.blocks:
            for frase in bloco.sentences:
                h.update(frase.speech.encode("utf-8", "replace"))
                h.update(b"\x00")
    return h.hexdigest()[:8]


@dataclass(frozen=True)
class Pecas:
    """O que `montar` liga por dentro, exposto pra quem nao quer um `Player`.

    Existe por causa do M7: "preparar o livro" sintetiza o livro inteiro sem
    tocar nada — precisa do `Renderizador`, nao do player. Duplicar a receita
    la seria duplicar **a chave do cache de audio**, que e exatamente o lugar
    onde uma divergencia nao levanta erro: o preparo encheria uma pasta e a
    leitura leria outra, e o sintoma seria "preparei e continua lento".
    """

    trilha: Trilha
    render: Renderizador
    fabrica_cache: FabricaDeCache
    velocidade: float


def montar_pecas(
    doc: Document,
    cfg: Config,
    *,
    book_id: str = "",
    voz: str = "",
    velocidade: float | None = None,
    raiz: Path | None = None,
    livro_inteiro: bool = False,
) -> Pecas:
    """Documento + config -> trilha, renderizador e fabrica de cache.

    A ordem e a parte facil de errar: o cache depende do perfil, o perfil
    depende dos idiomas do livro, e os idiomas so sao conhecidos depois de
    montar a trilha.
    """
    from aidiobook.player import position
    from aidiobook.player.audiocache import CacheDeAudio
    from aidiobook.player.prerender import Renderizador
    from aidiobook.tts import registry as tts

    trilha = position.montar(doc, cfg.app.leitor)
    idiomas = sorted({e.frase.lang for e in trilha})

    sint = tts.Sintetizador(
        cfg,
        idioma_principal=doc.lang_prior,
        velocidade=velocidade,
        vozes={doc.lang_prior: voz} if voz else None,
    )
    efetiva = sint.escolher(doc.lang_prior).velocidade
    pausas = {
        "frase": cfg.app.leitor.pausa_entre_frases_ms,
        "paragrafo": cfg.app.leitor.pausa_entre_paragrafos_ms,
    }

    def fabrica_cache() -> CacheDeAudio:
        perfil = sint.perfil(idiomas)
        cache = CacheDeAudio(
            book_id or doc.book_id,
            chave_perfil=f"{perfil.chave()}-{impressao_da_fala(doc)}",
            sample_rate=perfil.sample_rate,
            parser_versao=doc.parser_version,
            raiz=raiz,
            descricao={"titulo": doc.title, "perfil": perfil.como_dict()},
        )
        cache.preparar(pausas=pausas)
        return cache

    render = Renderizador(
        sint, fabrica_cache(), trilha, cfg.desempenho.prerender, livro_inteiro=livro_inteiro
    )
    return Pecas(trilha=trilha, render=render, fabrica_cache=fabrica_cache, velocidade=efetiva)


def montar(
    doc: Document,
    cfg: Config,
    *,
    book_id: str = "",
    voz: str = "",
    velocidade: float | None = None,
    raiz: Path | None = None,
    dispositivo: Dispositivo | None = None,
) -> Player:
    """Liga documento + TTS + cache + saida e devolve um `Player` pronto.

    Existe pra que a CLI (e a UI do M6) nao precisem conhecer a ordem em que as
    pecas se encaixam — ver `montar_pecas`, que e a mesma receita sem a saida de
    audio.
    """
    pecas = montar_pecas(
        doc, cfg, book_id=book_id, voz=voz, velocidade=velocidade, raiz=raiz
    )
    return Player(
        doc,
        cfg,
        pecas.trilha,
        pecas.render,
        pecas.fabrica_cache,
        dispositivo=dispositivo,
        velocidade=pecas.velocidade,
    )
