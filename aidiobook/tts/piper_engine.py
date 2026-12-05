"""Piper via ONNX. Reprovado no portugues, aprovado como "modo leve" em ingles.

O bake-off do M1 varreu as quatro vozes `pt_BR` do Piper — aceleram na pontuacao
e erram palavras — e aprovou uma inglesa (`en_US-hfc_female-medium`). Ela fica
no catalogo porque roda a RTF ~0,09 contra ~0,6 do Kokoro: **em ingles** existe
um modo leve de verdade. Em portugues nao existe, e nao se deve inventar um
degradando a voz sob carga: e exatamente o que o gate do M1 proibiu.

⚠️ **A armadilha deste arquivo.** `PiperVoice.load()` cria a `InferenceSession`
com um `SessionOptions()` vazio e hardcoded — nao ha como passar o teto de
threads. Usar `load()` seria entregar todos os 16 nucleos ao ORT em silencio,
que e a restricao no. 2 do projeto violada sem nenhum aviso. Como `PiperVoice` e
um dataclass, montamos a sessao na mao. Isto ja foi provado no `bakeoff.py`.

Um modelo POR VOZ (ao contrario do Kokoro): trocar de voz Piper recarrega ~60 MB
de ONNX. Por isso o `registry` guarda uma instancia por voz.
"""

from __future__ import annotations

import json
import logging

import numpy as np

from aidiobook.paths import recurso
from aidiobook.settings import PiperCfg
from aidiobook.tts import resources
from aidiobook.tts.base import Fala, TTSIndisponivel

log = logging.getLogger(__name__)

# `length_scale` e o INVERSO da velocidade. Piso pra nao dividir por ~zero se o
# YAML vier com `velocidade: 0`.
VELOCIDADE_MIN = 0.1


class PiperEngine:
    """Implementa `base.TTSEngine` sobre `piper-tts`. Uma instancia por voz."""

    def __init__(self, cfg: PiperCfg, voz: str, *, threads: int, provider: str = "cpu") -> None:
        self._cfg = cfg
        self._voz = voz
        self._threads = threads
        self._provider = provider
        self._voice = None
        # Provisorio ate carregar: as vozes `medium` sao 22.050 Hz e as `high`
        # 22.050 tambem, mas o valor real vem do .onnx.json e e ele que vale.
        self.sample_rate = 22050

    # -- ciclo de vida ------------------------------------------------------ #
    def _motor(self):
        if self._voice is not None:
            return self._voice

        try:
            from piper import PiperVoice
            from piper.config import PiperConfig
        except ImportError as exc:  # pragma: no cover - depende do ambiente
            raise TTSIndisponivel(
                "pacote 'piper-tts' nao instalado. Rode: pip install -r requirements.txt"
            ) from exc

        pasta = recurso(self._cfg.pasta_modelos)
        modelo = pasta / f"{self._voz}.onnx"
        conf = pasta / f"{self._voz}.onnx.json"
        faltando = [p.name for p in (modelo, conf) if not p.exists()]
        if faltando:
            raise TTSIndisponivel(
                f"voz Piper incompleta: falta {', '.join(faltando)} em {pasta}. "
                "Rode scripts/get_voices.ps1."
            )

        with conf.open("r", encoding="utf-8") as fh:
            config = PiperConfig.from_dict(json.load(fh))

        # Ver o aviso no topo do modulo: nao troque isto por PiperVoice.load().
        self._voice = PiperVoice(
            config=config,
            session=resources.criar_sessao(
                str(modelo), threads=self._threads, provider=self._provider
            ),
        )
        self.sample_rate = int(config.sample_rate)
        log.info("piper %s carregado a %d Hz", self._voz, self.sample_rate)
        return self._voice

    def descarregar(self) -> None:
        if self._voice is not None:
            log.info("piper %s descarregado por ociosidade", self._voz)
        self._voice = None

    @property
    def carregado(self) -> bool:
        return self._voice is not None

    # -- sintese ------------------------------------------------------------ #
    def sintetizar(
        self, texto: str, *, voz: str, velocidade: float, idioma: str = "pt"
    ) -> Fala:
        """`voz` e `idioma` sao ignorados aqui, e isso e intencional.

        No Piper o idioma esta assado no modelo e a voz E o modelo — a
        instancia ja foi construida pra uma voz so. Os parametros ficam na
        assinatura porque o contrato e o mesmo do Kokoro; o `registry` e quem
        garante que a instancia certa recebeu a frase certa.
        """
        del idioma  # ver docstring
        texto = texto.strip()
        if not texto:
            return Fala(np.zeros(0, dtype=np.float32), self.sample_rate)

        from piper import SynthesisConfig

        if voz and voz != self._voz:
            raise TTSIndisponivel(
                f"esta instancia do Piper e da voz {self._voz!r}, nao {voz!r}. "
                "Use o registry para obter o engine da voz certa."
            )

        motor = self._motor()
        syn = SynthesisConfig(
            length_scale=1.0 / max(velocidade, VELOCIDADE_MIN),
            noise_scale=self._cfg.ruido,
            noise_w_scale=self._cfg.ruido_w,
        )
        pedacos = [ch.audio_int16_array for ch in motor.synthesize(texto, syn_config=syn)]
        if not pedacos:
            return Fala(np.zeros(0, dtype=np.float32), self.sample_rate)

        audio = np.concatenate(pedacos).astype(np.float32) / 32768.0
        return Fala(audio, self.sample_rate)
