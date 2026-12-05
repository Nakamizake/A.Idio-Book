"""TTS — sintese de voz, atras de uma interface, escolhida por config.

Adapta `LucyChan/lucy/audio/tts.py` com **uma mudanca obrigatoria**: `voz` e
`velocidade` sao parametros **por chamada**, nao fixos na construcao —

    def sintetizar(self, texto: str, *, voz: str, velocidade: float) -> Fala: ...

porque aqui a voz troca por idioma frase a frase e a velocidade muda em runtime,
coisas que a Lucy nunca precisou fazer.

Engines sao ONNX puro (`kokoro-onnx`, `piper-tts`). **Nada de torch/CUDA** — e
o que faz o mesmo codigo rodar na AMD de dev e na NVIDIA Blackwell do alvo.

`resources.py` e onde vive a restricao nº 2: `SessionOptions` com cap de
threads, load lazy e unload por ociosidade. Sem cap, o onnxruntime toma todos
os nucleos.
"""
