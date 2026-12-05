"""O contrato do TTS e as manipulacoes de audio que nao dependem de engine.

Adapta `LucyChan/lucy/audio/tts.py` com **uma mudanca obrigatoria**: `voz` e
`velocidade` sao parametros **por chamada**, nao fixos na construcao. Aqui a voz
troca por idioma frase a frase (livro portugues com citacao em ingles) e a
velocidade muda em runtime, coisas que a Lucy nunca precisou fazer. Se fossem
fixos, trocar a velocidade no player exigiria reconstruir o engine — ou seja,
recarregar 310 MB de ONNX pra mudar um float.

`idioma` tambem entra por chamada, e nao e redundante com `voz`: no Kokoro a voz
e o **timbre** e o idioma e o que escolhe o fonemizador do espeak-ng. A mesma
`af_heart` le portugues (mal) se voce mandar `idioma="pt"`. Quem casa os dois e
o `registry.Sintetizador`, justamente pra que esse erro nao seja possivel pelo
caminho normal.

As funcoes de audio deste modulo sao **puras e testaveis headless** — nada aqui
abre alto-falante nem carrega modelo.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

import numpy as np

# Codigo de idioma do espeak-ng, que Kokoro e Piper usam por baixo. O `language`
# do M3 devolve "pt"/"en"; o espeak quer "pt-br"/"en-us".
ESPEAK = {"pt": "pt-br", "en": "en-us"}

# Silencio abaixo disto e considerado "nada". -50 dBFS e conservador de
# proposito: os engines emitem um chiado de fundo baixissimo nas bordas, e um
# limiar apertado demais apararia o comeco de uma consoante surda ("p", "t").
LIMIAR_SILENCIO_DB = -50.0

# Nunca aparar tudo: uma frase inteira abaixo do limiar (um "hm" muito baixo)
# viraria audio de tamanho zero e o indice do cache passaria a ter uma frase
# com n_samples=0, que o player leria como "ja terminou".
MIN_AMOSTRAS = 64


@dataclass(frozen=True)
class Fala:
    """Audio sintetizado de UMA frase, pronto pro ring buffer ou pro cache."""

    audio: np.ndarray  # float32 mono, faixa -1.0..1.0
    sample_rate: int

    @property
    def segundos(self) -> float:
        return len(self.audio) / self.sample_rate if self.sample_rate else 0.0

    @property
    def vazia(self) -> bool:
        return len(self.audio) == 0


@runtime_checkable
class TTSEngine(Protocol):
    """O contrato. Uma implementacao por engine ONNX (kokoro, piper)."""

    sample_rate: int

    def sintetizar(
        self, texto: str, *, voz: str, velocidade: float, idioma: str = "pt"
    ) -> Fala: ...

    def descarregar(self) -> None:
        """Solta a sessao ONNX e a memoria dela.

        Nao e refinamento: com `provider: dml` o DirectML NAO libera VRAM
        enquanto a sessao existir, e o app ficaria sentado na VRAM que ele
        precisa pro Blender. Ver `performance.yaml > descarregar_modelo_apos_min`.
        """


class TTSIndisponivel(RuntimeError):
    """Engine pedido nao pode ser construido (pacote ou modelo faltando).

    Existe separado de `RuntimeError` porque a UI trata os dois casos de forma
    diferente: modelo faltando vira "reinstale o app", enquanto uma falha de
    sintese no meio da leitura vira "pulei esta frase" e a leitura continua.
    """


# --------------------------------------------------------------------------- #
#  Audio puro
# --------------------------------------------------------------------------- #
def _amplitude_limiar(db: float) -> float:
    return float(10.0 ** (db / 20.0))


def aparar_silencio(audio: np.ndarray, *, limiar_db: float = LIMIAR_SILENCIO_DB) -> np.ndarray:
    """Corta o silencio das DUAS pontas da frase.

    Motivo, e ele e o motivo de existir do gapless: os engines emitem padding —
    o Kokoro poe ~50-150 ms de silencio no fim de cada `create()`. Sem aparar,
    um livro de 24 mil frases acumula esse padding 24 mil vezes e a narracao
    fica com um soluco entre cada frase. A pausa entre frases passa a ser
    **decisao nossa** (`leitor.pausa_entre_frases_ms`), nao sobra do modelo.
    """
    if audio.size == 0:
        return audio

    forte = np.flatnonzero(np.abs(audio) > _amplitude_limiar(limiar_db))
    if forte.size == 0:
        # Frase inteira no silencio. Devolve um toco em vez de nada — ver
        # MIN_AMOSTRAS: n_samples=0 no indice viraria "capitulo acabou".
        return audio[:MIN_AMOSTRAS]

    inicio, fim = int(forte[0]), int(forte[-1]) + 1
    if fim - inicio < MIN_AMOSTRAS:
        fim = min(len(audio), inicio + MIN_AMOSTRAS)
    return audio[inicio:fim]


def silencio(ms: int, sample_rate: int) -> np.ndarray:
    """Um bloco de silencio, em float32. E assim que a pausa e construida."""
    return np.zeros(max(0, int(sample_rate * ms / 1000)), dtype=np.float32)


def reamostrar(audio: np.ndarray, de: int, para: int) -> np.ndarray:
    """Converte a taxa de amostragem por interpolacao linear.

    Interpolacao linear e um reamostrador ruim, e esta aqui **de proposito**,
    sabendo disso. Ela so roda no caso misto: livro portugues (Kokoro, 24 kHz)
    com frases inglesas na voz "modo leve" (Piper `hfc_female`, 22,05 kHz). Um
    arquivo PCM tem UMA taxa; sem isto, as frases inglesas sairiam com o pitch
    errado ou quebrariam o indice.

    Na config padrao (Kokoro nos dois idiomas) isto nunca executa. Se um dia
    executar em livro de verdade e incomodar no ouvido, a correcao certa e um
    polifasico (`scipy.signal.resample_poly`) — nao mexer no limiar daqui.
    """
    if de == para or audio.size == 0:
        return audio
    n_saida = int(round(len(audio) * para / de))
    if n_saida <= 0:
        return np.zeros(0, dtype=np.float32)
    # endpoint=False nos dois lados: a grade de saida cobre o mesmo intervalo
    # de tempo da de entrada, sem esticar a ultima amostra.
    origem = np.arange(len(audio), dtype=np.float64)
    destino = np.linspace(0, len(audio), n_saida, endpoint=False, dtype=np.float64)
    return np.interp(destino, origem, audio).astype(np.float32)


def para_int16(audio: np.ndarray) -> np.ndarray:
    """float32 -1..1 -> int16, com clip.

    O clip nao e paranoia: o Kokoro passa de 1.0 em picos de vogal aberta, e sem
    ele o cast estoura e vira um estalo (o valor da a volta pro negativo).
    """
    return (np.clip(audio, -1.0, 1.0) * 32767.0).astype(np.int16)


def de_int16(audio: np.ndarray) -> np.ndarray:
    """int16 -> float32 -1..1. O caminho de volta, pra ler o cache."""
    return audio.astype(np.float32) / 32768.0
