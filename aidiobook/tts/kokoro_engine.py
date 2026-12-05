"""Kokoro-82M via ONNX. O engine que venceu o bake-off do M1 nos DOIS idiomas.

O palpite antes do M1 era Piper no portugues e Kokoro no ingles. Saiu invertido:
as quatro vozes Piper pt_BR aceleram na pontuacao e erram palavras, e `pm_santa`
foi a unica aprovada nos dois trechos portugueses. O custo disso e o RTF —
0,63 em PT contra 0,05-0,08 do Piper — e e o M4/M5 que paga essa conta.

Um modelo, muitas vozes: os 310 MB do `.onnx` servem todas as vozes, e o
`voices-v1.0.bin` e so a tabela de estilos. Por isso o engine e construido uma
vez e a voz e parametro de chamada — trocar de voz nao recarrega nada.
"""

from __future__ import annotations

import logging

import numpy as np

from aidiobook.paths import recurso
from aidiobook.settings import KokoroCfg
from aidiobook.tts import resources
from aidiobook.tts.base import ESPEAK, Fala, TTSIndisponivel

log = logging.getLogger(__name__)

# Faixa que o proprio kokoro-onnx exige (`assert` dentro do `create`). Nossa
# `settings.VELOCIDADES` cabe inteira aqui, mas a UI escreve num YAML que ele
# pode editar a mao — e um assert estourando no meio de um livro de 10 h e a
# pior forma possivel de recusar um numero fora da faixa.
VELOCIDADE_MIN = 0.5
VELOCIDADE_MAX = 2.0

TAXA = 24000  # kokoro-onnx v1.0; confirmado pelo retorno de `create()`


class KokoroEngine:
    """Implementa `base.TTSEngine` sobre `kokoro-onnx`."""

    def __init__(self, cfg: KokoroCfg, *, threads: int, provider: str = "cpu") -> None:
        self._cfg = cfg
        self._threads = threads
        self._provider = provider
        self._kokoro = None  # carga preguicosa: ver `_motor()`
        self.sample_rate = TAXA

    # -- ciclo de vida ------------------------------------------------------ #
    def _motor(self):
        """Carrega o modelo na primeira frase, nao na construcao.

        Importa porque a UI (M6) constroi o `Sintetizador` ao abrir a janela, e
        pagar 310 MB e ~2 s de carga so pra mostrar a lista de livros seria
        cobrar do usuario por algo que ele talvez nem use nesta sessao.
        """
        if self._kokoro is not None:
            return self._kokoro

        try:
            from kokoro_onnx import Kokoro
        except ImportError as exc:  # pragma: no cover - depende do ambiente
            raise TTSIndisponivel(
                "pacote 'kokoro-onnx' nao instalado. Rode: pip install -r requirements.txt"
            ) from exc

        modelo = recurso(self._cfg.modelo)
        vozes = recurso(self._cfg.vozes)
        faltando = [p.name for p in (modelo, vozes) if not p.exists()]
        if faltando:
            raise TTSIndisponivel(
                f"modelo de voz nao encontrado: {', '.join(faltando)}. "
                f"Esperado em {modelo.parent}. Rode scripts/get_voices.ps1."
            )

        sessao = resources.criar_sessao(
            str(modelo), threads=self._threads, provider=self._provider
        )
        self._kokoro = Kokoro.from_session(sessao, str(vozes))
        log.info(
            "kokoro carregado (%s)",
            resources.descricao_do_ambiente(self._provider, self._threads),
        )
        return self._kokoro

    def descarregar(self) -> None:
        """Solta a sessao. Com `provider: dml` isto e o que devolve a VRAM."""
        if self._kokoro is not None:
            log.info("kokoro descarregado por ociosidade")
        self._kokoro = None

    @property
    def carregado(self) -> bool:
        return self._kokoro is not None

    # -- sintese ------------------------------------------------------------ #
    def vozes(self) -> list[str]:
        """Vozes que o `.bin` contem. NAO e a lista que a UI oferece.

        Quem manda no seletor e `voice.yaml > catalogo` — as que passaram no
        ouvido. Isto aqui serve pra dar mensagem de erro decente quando o YAML
        pedir uma voz que nao existe no arquivo.
        """
        return sorted(self._motor().voices)

    def sintetizar(
        self, texto: str, *, voz: str, velocidade: float, idioma: str = "pt"
    ) -> Fala:
        texto = texto.strip()
        if not texto:
            return Fala(np.zeros(0, dtype=np.float32), self.sample_rate)

        motor = self._motor()
        if voz not in motor.voices:
            raise TTSIndisponivel(
                f"voz {voz!r} nao existe em {recurso(self._cfg.vozes).name}. "
                f"Disponiveis: {', '.join(sorted(motor.voices)[:12])}…"
            )

        vel = min(VELOCIDADE_MAX, max(VELOCIDADE_MIN, velocidade))
        # `lang` escolhe o fonemizador do espeak-ng; `voice` e so o timbre. Sao
        # independentes de proposito no Kokoro — e por isso que passar os dois
        # casados e responsabilidade do `registry.Sintetizador`.
        amostras, taxa = motor.create(texto, voice=voz, speed=vel, lang=ESPEAK.get(idioma, "pt-br"))
        self.sample_rate = int(taxa)
        return Fala(np.asarray(amostras, dtype=np.float32), self.sample_rate)
