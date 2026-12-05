"""A restricao no. 2 do projeto, em codigo.

> "Nao pode pesar. Ele renderiza 3D / edita video / anima nesse PC."

Sem este modulo o `onnxruntime` abre **uma thread por nucleo** e o processo roda
em prioridade normal — que e exatamente o comportamento proibido. Nada aqui e
otimizacao: e o que faz o app sair da frente do Blender dele sozinho.

Tres controles, em ordem de importancia:

1. **`opcoes_sessao()`** — `intra_op_num_threads` do `performance.yaml`. E o
   unico que o ORT respeita de verdade.
2. **`fixar_ambiente()`** — `OMP_NUM_THREADS` e amigos, e **tem que rodar antes
   do primeiro import de onnxruntime**. Algumas builds do ORT e das libs
   matematicas que ele carrega so leem essas variaveis no import; depois e
   tarde. E cinto e suspensorio: o controle de verdade e o item 1.
3. **`aplicar_prioridade()`** — `below_normal` no processo. Por processo, nao
   por thread; funciona porque o callback de audio roda numa thread do PortAudio
   que o Windows ja prioriza (WASAPI).

Este modulo **nao importa `onnxruntime` no topo** de proposito: importar aqui
tornaria impossivel `fixar_ambiente()` ser chamado a tempo por quem importa
`resources`.
"""

from __future__ import annotations

import contextlib
import logging
import os
import threading
import time
from typing import TYPE_CHECKING, Any

import psutil

if TYPE_CHECKING:  # pragma: no cover - so pro type checker
    import onnxruntime as ort

log = logging.getLogger(__name__)

# Nome do provider do DirectML no onnxruntime. Qualquer GPU DX12, driver padrao
# do Windows, sem CUDA/ROCm/torch — e por isso que ele e a unica rota de GPU
# aceitavel aqui (a maquina de dev e AMD, a dele e NVIDIA Blackwell).
PROVIDER_DML = "DmlExecutionProvider"
PROVIDER_CPU = "CPUExecutionProvider"


def fixar_ambiente(threads: int) -> None:
    """Poe o teto de threads no ambiente. Chame ANTES de importar onnxruntime.

    `setdefault` e nao atribuicao: se ele exportou `OMP_NUM_THREADS` na maquina
    dele por causa de outro programa, a escolha dele vale.
    """
    n = str(max(1, threads))
    for var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ.setdefault(var, n)


def aplicar_prioridade(prioridade: str = "below_normal") -> bool:
    """Prioridade do processo. True se aplicou.

    Falhar aqui nao e erro: em Linux `BELOW_NORMAL_PRIORITY_CLASS` nem existe
    (restricao no. 5 — o codigo e OS-agnostico), e num container pode faltar
    permissao. O app roda mais "pesado" e segue.
    """
    if prioridade == "normal":
        return False
    try:
        alvo = psutil.BELOW_NORMAL_PRIORITY_CLASS  # type: ignore[attr-defined]
    except AttributeError:  # nao-Windows
        alvo = 10  # nice positivo = mais educado, equivalente POSIX
    try:
        psutil.Process().nice(alvo)
    except (psutil.Error, OSError, ValueError) as exc:
        log.warning("nao consegui baixar a prioridade do processo: %s", exc)
        return False
    return True


def opcoes_sessao(threads: int) -> ort.SessionOptions:
    """`SessionOptions` com o teto de threads — o controle que o ORT obedece."""
    import onnxruntime as ort

    so = ort.SessionOptions()
    so.intra_op_num_threads = max(1, threads)
    # 1 de proposito: `inter_op` paraleliza ramos independentes do grafo, e
    # nestes modelos de TTS praticamente nao ha ramo paralelo. Deixar o default
    # so abriria mais threads pra fazer nada.
    so.inter_op_num_threads = 1
    return so


def provedores(provider: str) -> list[str]:
    """Lista de execution providers, ja com o fallback resolvido.

    `dml` pedido mas indisponivel **nao e erro fatal**: o wheel instalado pode
    ser o `onnxruntime` normal (sem DirectML) e derrubar o app por causa disso
    seria trocar "um pouco mais lento" por "nao abre". Cai pra CPU e registra.
    """
    import onnxruntime as ort

    if provider.lower() != "dml":
        return [PROVIDER_CPU]

    if PROVIDER_DML not in ort.get_available_providers():
        log.warning(
            "provider 'dml' pedido em performance.yaml mas o DirectML nao esta "
            "disponivel neste onnxruntime (instale 'onnxruntime-directml'). "
            "Usando CPU."
        )
        return [PROVIDER_CPU]

    # CPU fica na lista como fallback POR OPERADOR: se um no do grafo nao tiver
    # kernel DirectML, o ORT roda aquele no na CPU em vez de falhar a sessao.
    return [PROVIDER_DML, PROVIDER_CPU]


def criar_sessao(modelo: str, *, threads: int, provider: str) -> ort.InferenceSession:
    """A unica forma correta de abrir um .onnx neste projeto.

    Todo caminho que abre sessao passa por aqui — inclusive o
    `piper_engine`, que precisa montar a sessao na mao porque
    `PiperVoice.load()` cria um `SessionOptions()` vazio, hardcoded.
    """
    import onnxruntime as ort

    return ort.InferenceSession(
        modelo,
        sess_options=opcoes_sessao(threads),
        providers=provedores(provider),
    )


# --------------------------------------------------------------------------- #
#  Medicao
# --------------------------------------------------------------------------- #
class PicoDeRAM:
    """Amostra o RSS do processo numa thread ate ser parado.

    Medir so no fim nao serve: o pico acontece DURANTE a inferencia e o
    onnxruntime ja devolveu os buffers quando a chamada retorna.

    (Ha uma copia disto em `scripts/bakeoff.py`. E de proposito: aquele script e
    o registro do M1, ja rodado e julgado no ouvido, e nao se mexe nele.)
    """

    def __init__(self, intervalo: float = 0.05) -> None:
        self._proc = psutil.Process()
        self._intervalo = intervalo
        self._parar = threading.Event()
        self._thread: threading.Thread | None = None
        self.base_mb = 0.0
        self.pico_mb = 0.0

    def __enter__(self) -> PicoDeRAM:
        self.base_mb = self.pico_mb = self._proc.memory_info().rss / 1024 / 1024
        self._thread = threading.Thread(target=self._amostrar, name="pico-ram", daemon=True)
        self._thread.start()
        return self

    def _amostrar(self) -> None:
        while not self._parar.wait(self._intervalo):
            try:
                mb = self._proc.memory_info().rss / 1024 / 1024
            except psutil.Error:
                return
            self.pico_mb = max(self.pico_mb, mb)

    def __exit__(self, *_exc: object) -> None:
        self._parar.set()
        if self._thread:
            self._thread.join(timeout=1.0)

    @property
    def acima_da_base_mb(self) -> float:
        return max(0.0, self.pico_mb - self.base_mb)


def cpu_do_sistema() -> float:
    """% de CPU do sistema. E o sinal que pausa o pre-render (M5).

    Do SISTEMA e nao do processo de proposito: quem tem que fazer o app se calar
    e o Blender dele, que roda em outro processo.

    ⚠️ Use `MedidorDeCPU` se mais de um lugar for perguntar. `cpu_percent` mede
    "desde a ultima chamada" num estado GLOBAL do psutil: dois chamadores em
    threads diferentes roubam a janela um do outro e os dois leem numero
    errado. Esta funcao existe pro caso de UM chamador so.
    """
    with contextlib.suppress(psutil.Error):
        return float(psutil.cpu_percent(interval=None))
    return 0.0


class MedidorDeCPU:
    """% de CPU do sistema, com janela propria por instancia.

    Faz a conta a partir de `cpu_times()` em vez de `cpu_percent()` justamente
    para nao disputar o estado global do psutil com a tela de Desempenho (M6) —
    duas leituras concorrentes se anulariam, e o numero que decide se o
    pre-render pausa nao pode ser ruido.

    `intervalo_min` existe porque delta curto demais nao mede carga, mede
    escalonador: entre duas leituras de 10 ms, um nucleo que acordou uma vez ja
    parece 100%.
    """

    def __init__(self, intervalo_min: float = 0.5) -> None:
        self._intervalo_min = intervalo_min
        self._lock = threading.Lock()
        self._marca: Any = None
        self._quando = 0.0
        self._ultimo = 0.0

    def ler(self) -> float:
        with self._lock:
            agora = time.monotonic()
            if self._marca is not None and agora - self._quando < self._intervalo_min:
                return self._ultimo
            try:
                atual = psutil.cpu_times()
            except psutil.Error:
                return self._ultimo

            anterior, self._marca, self._quando = self._marca, atual, agora
            if anterior is None:
                return self._ultimo

            total = _tempo_total(atual) - _tempo_total(anterior)
            ocupado = _tempo_ocupado(atual) - _tempo_ocupado(anterior)
            if total > 0:
                self._ultimo = max(0.0, min(100.0, 100.0 * ocupado / total))
            return self._ultimo


def _tempo_total(t: Any) -> float:
    """Soma dos campos de `cpu_times()`, com a correcao do Linux.

    Mesma conta do `psutil.cpu_percent` — inclusive o detalhe de `guest`, que no
    Linux ja esta contado dentro de `user` e seria somado duas vezes.
    """
    tot = sum(float(v) for v in t)
    return tot - float(getattr(t, "guest", 0.0)) - float(getattr(t, "guest_nice", 0.0))


def _tempo_ocupado(t: Any) -> float:
    return _tempo_total(t) - float(t.idle) - float(getattr(t, "iowait", 0.0))


def descricao_do_ambiente(provider: str, threads: int) -> str:
    """Uma linha pro log e pra tela de Desempenho (M6). So leitura."""
    try:
        import onnxruntime as ort

        versao = ort.__version__
        ativos = ", ".join(provedores(provider))
    except Exception as exc:  # noqa: BLE001 - diagnostico nunca derruba nada
        return f"onnxruntime indisponivel ({type(exc).__name__}: {exc})"
    nucleos: Any = psutil.cpu_count(logical=True) or "?"
    return f"onnxruntime {versao} · {ativos} · {threads} de {nucleos} threads"
