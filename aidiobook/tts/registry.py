"""A porta de entrada do TTS: escolhe engine e voz por idioma, e cuida da RAM.

Duas coisas moram aqui, e elas resolvem problemas diferentes:

- **`make_tts`** — a fabrica burra, uma linha de YAML vira uma instancia. E o
  equivalente do `make_tts` da LucyChan.
- **`Sintetizador`** — a fachada que o `render` (M4) e o player (M5) usam. Ela
  existe por causa de tres coisas que a fabrica sozinha nao resolve:

  1. **Um livro tem mais de um idioma.** O `language.py` do M3 marca frase a
     frase, e o Springer portugues cheio de citacao inglesa e caso real. A voz
     e escolhida **por frase**, e trocar de voz nao pode significar recarregar
     modelo — dai o cache de engines por chave.
  2. **Um arquivo PCM tem UMA taxa de amostragem.** Se o portugues sai do
     Kokoro (24 kHz) e o ingles do Piper "modo leve" (22,05 kHz), alguem tem que
     reamostrar antes de gravar. Esse alguem e aqui.
  3. **Modelo carregado ocioso e RAM (ou VRAM) tomada a toa.** O
     `descarregar_modelo_apos_min` do `performance.yaml` so vira comportamento
     se algo contar o tempo — e com `provider: dml` isso deixa de ser
     refinamento, porque o DirectML nao devolve VRAM enquanto a sessao existe.

`Perfil` e o terceiro cidadao: e a descricao completa de **como** um livro foi
renderizado, e serve de chave do cache de audio. Sem ele, trocar a voz e reusar
o cache faria o livro trocar de narrador no meio do capitulo.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from dataclasses import dataclass

from aidiobook.paths import recurso
from aidiobook.settings import Config
from aidiobook.tts import resources
from aidiobook.tts.base import Fala, TTSEngine, TTSIndisponivel, reamostrar

log = logging.getLogger(__name__)

# Taxa nominal por engine, descoberta SEM carregar o modelo. O cache precisa
# saber a taxa antes da primeira frase (ela vai no manifesto), e carregar 310 MB
# de ONNX so pra descobrir um inteiro seria absurdo.
TAXA_KOKORO = 24000
TAXA_PIPER_PADRAO = 22050

# De quanto em quanto tempo o vigia acorda pra ver se ja pode descarregar.
# 30 s: fino o bastante pra um teto de 10 min e grosso o bastante pra a thread
# nao aparecer no medidor de CPU da tela de Desempenho.
INTERVALO_VIGIA_S = 30.0

# Engine e voz viram NOME DE PASTA no cache de audio (ver `Perfil.chave`), e
# tambem nome de arquivo no Piper (`{voz}.onnx`). Um nome com `/`, `\` ou `..`
# escreveria fora de `%LOCALAPPDATA%`. Hoje isso so poderia vir do YAML dele ou
# do `--voz` da CLI; **no M6 vira parametro de requisicao HTTP**, e a validacao
# deixa de ser teorica. Comeca com alfanumerico de proposito: assim `..` e `.`
# nao passam sem precisar de caso especial.
_NOME_SEGURO = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


def nome_seguro(valor: str) -> bool:
    """O nome pode virar componente de caminho sem escapar da pasta?"""
    return bool(_NOME_SEGURO.fullmatch(valor or ""))


def taxa_nominal(engine: str, voz: str, cfg: Config) -> int:
    """Taxa de amostragem de um par engine/voz, sem carregar o modelo.

    No Kokoro e constante. No Piper esta no `.onnx.json` ao lado do modelo — um
    JSON de alguns KB, nao o modelo. Arquivo ausente cai no padrao em vez de
    quebrar: quem reclama de modelo faltando e o engine, na hora de sintetizar,
    com uma mensagem que diz o que baixar.
    """
    if engine == "piper":
        conf = recurso(cfg.voz.piper.pasta_modelos) / f"{voz}.onnx.json"
        try:
            with conf.open("r", encoding="utf-8") as fh:
                return int(json.load(fh)["audio"]["sample_rate"])
        except (OSError, KeyError, ValueError, TypeError):
            return TAXA_PIPER_PADRAO
    return TAXA_KOKORO


def make_tts(cfg: Config, *, engine: str, voz: str = "") -> TTSEngine:
    """Constroi UM engine. `voz` so importa no Piper (um modelo por voz).

    Nao carrega o ONNX aqui: os dois engines sao preguicosos e so leem o disco
    na primeira frase. Construir e barato de proposito — a UI monta isto ao
    abrir a janela.
    """
    inf = cfg.desempenho.inferencia
    nome = (engine or "kokoro").lower()

    if nome == "kokoro":
        from aidiobook.tts.kokoro_engine import KokoroEngine

        return KokoroEngine(cfg.voz.kokoro, threads=inf.threads, provider=inf.provider)

    if nome == "piper":
        from aidiobook.tts.piper_engine import PiperEngine

        if not voz:
            raise TTSIndisponivel("engine 'piper' exige uma voz (um modelo .onnx por voz)")
        return PiperEngine(cfg.voz.piper, voz, threads=inf.threads, provider=inf.provider)

    raise TTSIndisponivel(
        f"engine de TTS desconhecido: {engine!r}. Conhecidos: kokoro, piper. "
        "Corrija `por_idioma` em config/voice.yaml."
    )


# --------------------------------------------------------------------------- #
#  Perfil de render — a chave do cache de audio
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Escolha:
    """O que sera usado para UM idioma."""

    idioma: str
    engine: str
    voz: str
    velocidade: float


@dataclass(frozen=True)
class Perfil:
    """Como um livro foi (ou sera) renderizado. Identidade do cache de audio.

    Precisa cobrir **todos** os idiomas do livro, e nao so o principal, porque a
    frase inglesa de um livro portugues tambem vai pro mesmo arquivo PCM: se o
    perfil so guardasse o portugues, trocar a voz inglesa reusaria silenciosamente
    o audio antigo e o livro trocaria de narrador no meio.
    """

    escolhas: tuple[Escolha, ...]
    idioma_principal: str
    sample_rate: int

    @property
    def principal(self) -> Escolha:
        for e in self.escolhas:
            if e.idioma == self.idioma_principal:
                return e
        return self.escolhas[0]

    def chave(self) -> str:
        """Nome de pasta: legivel na frente, exato atras.

        A parte legivel existe pra que abrir `%LOCALAPPDATA%` e entender o que
        esta ali seja possivel; o hash existe porque a parte legivel so mostra o
        idioma principal e duas configs diferentes poderiam colidir.
        """
        p = self.principal
        cru = "|".join(f"{e.idioma}:{e.engine}:{e.voz}:{e.velocidade:.2f}" for e in self.escolhas)
        digest = hashlib.sha256(f"{cru}|{self.sample_rate}".encode()).hexdigest()[:8]
        return f"{p.engine}-{p.voz}-{p.velocidade:.2f}x-{digest}"

    def como_dict(self) -> dict:
        return {
            "idioma_principal": self.idioma_principal,
            "sample_rate": self.sample_rate,
            "escolhas": [
                {"idioma": e.idioma, "engine": e.engine, "voz": e.voz, "velocidade": e.velocidade}
                for e in self.escolhas
            ],
        }

    def rotulo(self) -> str:
        return " · ".join(
            f"{e.idioma}: {e.engine}/{e.voz} a {e.velocidade:.2f}x" for e in self.escolhas
        )


# --------------------------------------------------------------------------- #
#  Sintetizador
# --------------------------------------------------------------------------- #
class Sintetizador:
    """Frase + idioma -> audio, com a voz certa e na taxa do cache.

    Thread-safe porque tem que ser: no M5 o feeder e o pre-render sintetizam ao
    mesmo tempo, e o vigia de ociosidade descarrega numa terceira thread.
    """

    def __init__(
        self,
        cfg: Config,
        *,
        idioma_principal: str = "pt",
        velocidade: float | None = None,
        vozes: dict[str, str] | None = None,
    ) -> None:
        self._cfg = cfg
        self._idioma_principal = (idioma_principal or "pt").lower().split("-")[0]
        self._velocidade = velocidade
        self._vozes = dict(vozes or {})
        self._engines: dict[str, TTSEngine] = {}
        self._lock = threading.RLock()
        self._ultimo_uso = time.monotonic()
        self._vigia: threading.Thread | None = None
        self._parar = threading.Event()

        p = self.escolher(self._idioma_principal)
        self.sample_rate = taxa_nominal(p.engine, p.voz, cfg)

    # -- velocidade --------------------------------------------------------- #
    @property
    def velocidade(self) -> float | None:
        """`None` = seguir o que o `voice.yaml` diz para cada idioma."""
        return self._velocidade

    @velocidade.setter
    def velocidade(self, valor: float | None) -> None:
        """Troca a velocidade SEM tocar nos modelos carregados.

        E o motivo de `velocidade` ser parametro por chamada e nao campo do
        engine (ver `tts/base.py`): recarregar 310 MB de ONNX pra mudar um float
        seria um silencio de segundos toda vez que ele apertasse "+" no player.
        A `sample_rate` nao muda com a velocidade, entao o stream de audio e o
        ring continuam validos — o que muda e a chave do cache.
        """
        self._velocidade = None if valor is None else float(valor)

    # -- escolha ------------------------------------------------------------ #
    def escolher(self, idioma: str) -> Escolha:
        """Engine, voz e velocidade de um idioma, com os overrides aplicados.

        `Voz.para_idioma` ja cai no portugues para um idioma desconhecido (uma
        citacao em frances vira voz portuguesa em vez de travar a leitura).

        Engine e voz saem daqui **validados**, porque e daqui que eles seguem
        para `Perfil.chave()` e viram nome de pasta. Uma voz forcada invalida e
        ignorada (a CLI/UI erram, o livro continua tocando); uma config
        invalida levanta `TTSIndisponivel`, do mesmo jeito que um engine
        desconhecido ja levantava — nao existe voz certa pra qual cair, e
        narrar em silencio com outra voz seria pior que dizer o que houve.
        """
        codigo = (idioma or "pt").lower().split("-")[0]
        base = self._cfg.voz.para_idioma(codigo)
        engine, voz = base.engine, base.voz

        forcada = self._vozes.get(codigo)
        if forcada and not nome_seguro(forcada):
            log.warning(
                "voz %r ignorada: nome invalido (so letras, digitos, ponto, _ e -)", forcada
            )
        elif forcada:
            voz = forcada
            engine = self._engine_da_voz(codigo, forcada, engine)

        if not (nome_seguro(engine) and nome_seguro(voz)):
            raise TTSIndisponivel(
                f"engine/voz invalidos para {codigo!r}: {engine!r}/{voz!r}. "
                "Use so letras, digitos, ponto, _ e -. Corrija `por_idioma` em "
                "config/voice.yaml."
            )

        vel = (
            self._velocidade
            if self._velocidade is not None
            else self._cfg.voz.velocidade_para(codigo)
        )
        return Escolha(idioma=codigo, engine=engine, voz=voz, velocidade=float(vel))

    def _engine_da_voz(self, idioma: str, voz: str, padrao: str) -> str:
        """De qual engine e uma voz forcada? O catalogo do M1 e quem sabe.

        Voz fora do catalogo nao e recusada — a CLI e ferramenta de quem
        desenvolve, e avaliar uma voz nova exige poder pedi-la. Mas leva aviso:
        no seletor da UI (M6) ela nao apareceria, porque nao passou no ouvido.
        """
        for opcao in self._cfg.voz.catalogo_de(idioma):
            if opcao.voz == voz:
                return opcao.engine
        log.warning(
            "voz %r nao esta no catalogo de %r (nao passou pelo bake-off); "
            "assumindo engine %r",
            voz,
            idioma,
            padrao,
        )
        return padrao

    def perfil(self, idiomas: list[str] | None = None) -> Perfil:
        """O `Perfil` deste sintetizador para os idiomas que o livro contem."""
        codigos = [self._idioma_principal]
        for i in idiomas or []:
            c = (i or "pt").lower().split("-")[0]
            if c not in codigos:
                codigos.append(c)
        return Perfil(
            escolhas=tuple(self.escolher(c) for c in codigos),
            idioma_principal=self._idioma_principal,
            sample_rate=self.sample_rate,
        )

    # -- engines ------------------------------------------------------------ #
    def _engine(self, escolha: Escolha) -> TTSEngine:
        # Chave por (engine, voz): o Kokoro serve todas as vozes com um modelo
        # so, mas o Piper e um modelo POR voz. Chavear so por engine faria as
        # duas vozes Piper brigarem pela mesma instancia.
        chave = f"{escolha.engine}:{escolha.voz}" if escolha.engine == "piper" else escolha.engine
        with self._lock:
            motor = self._engines.get(chave)
            if motor is None:
                motor = make_tts(self._cfg, engine=escolha.engine, voz=escolha.voz)
                self._engines[chave] = motor
                self._iniciar_vigia()
            return motor

    # -- sintese ------------------------------------------------------------ #
    def falar(self, texto: str, *, idioma: str = "") -> Fala:
        """Sintetiza uma frase e devolve o audio JA na taxa do cache."""
        escolha = self.escolher(idioma or self._idioma_principal)
        motor = self._engine(escolha)

        with self._lock:
            self._ultimo_uso = time.monotonic()
        fala = motor.sintetizar(
            texto, voz=escolha.voz, velocidade=escolha.velocidade, idioma=escolha.idioma
        )
        with self._lock:
            self._ultimo_uso = time.monotonic()

        if fala.sample_rate != self.sample_rate and not fala.vazia:
            # So acontece no caso misto (ver o topo do modulo). Registra em
            # DEBUG e nao em WARNING: e config valida, nao defeito.
            log.debug(
                "reamostrando %d -> %d Hz (%s/%s)",
                fala.sample_rate,
                self.sample_rate,
                escolha.engine,
                escolha.voz,
            )
            return Fala(
                reamostrar(fala.audio, fala.sample_rate, self.sample_rate), self.sample_rate
            )
        return fala

    # -- ociosidade --------------------------------------------------------- #
    def _iniciar_vigia(self) -> None:
        minutos = self._cfg.desempenho.inferencia.descarregar_modelo_apos_min
        if minutos <= 0 or self._vigia is not None:
            return
        self._vigia = threading.Thread(target=self._vigiar, name="tts-ocioso", daemon=True)
        self._vigia.start()

    def _vigiar(self) -> None:
        """Descarrega o modelo depois de N minutos sem uma frase.

        Precisa ser uma thread, e nao uma checagem na proxima chamada: o caso
        que interessa e justamente aquele em que nao ha proxima chamada (ele
        pausou o livro e foi abrir o Blender).
        """
        limite = self._cfg.desempenho.inferencia.descarregar_modelo_apos_min * 60
        while not self._parar.wait(INTERVALO_VIGIA_S):
            with self._lock:
                ocioso = time.monotonic() - self._ultimo_uso
                if ocioso < limite or not self._engines:
                    continue
                log.info("%.0f min sem sintetizar — descarregando modelos", ocioso / 60)
                self._descarregar_sem_lock()

    def _descarregar_sem_lock(self) -> None:
        for motor in self._engines.values():
            try:
                motor.descarregar()
            except Exception:  # noqa: BLE001 - descarregar nunca derruba o app
                log.exception("falha ao descarregar engine")
        self._engines.clear()

    def descarregar(self) -> None:
        """Solta os modelos agora. Idempotente."""
        with self._lock:
            self._descarregar_sem_lock()

    def fechar(self) -> None:
        self._parar.set()
        if self._vigia is not None:
            self._vigia.join(timeout=INTERVALO_VIGIA_S + 1)
            self._vigia = None
        self.descarregar()

    def __enter__(self) -> Sintetizador:
        resources.fixar_ambiente(self._cfg.desempenho.inferencia.threads)
        return self

    def __exit__(self, *_exc: object) -> None:
        self.fechar()
