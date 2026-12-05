"""Player — o nucleo. Toca o livro de forma continua e sem clique.

**Nao copie `LucyChan/lucy/audio/playback.py`.** Ela abre um `OutputStream` por
fala; num audiobook de 10 h isso e um clique audivel a cada frase. Aqui:

- **um `OutputStream` persistente** + ring buffer limitado (~30 s). O callback
  so drena o ring: **nunca sintetiza, nunca bloqueia**, e em underrun preenche
  zeros e segue — jamais `CallbackStop`.
- **thread feeder** pega a proxima frase (do cache, ou sintetiza), apara
  silencio das pontas e injeta pausa controlada.
- **`prerender.py`** corre a frente do feeder, em prioridade baixa e
  throttleado por CPU: ele abrindo o Blender = o app sai da frente sozinho.
- **contador de geracao `_gen`** no seek: e o detalhe que impede um chunk
  produzido *antes* do seek de vazar pro ring *depois* dele.
- **posicao reportada a UI vem do callback**, nao do feeder — unica forma de o
  texto destacado bater com o alto-falante.

`audiocache.py` tem duas camadas, e a segunda **e** o artefato de export: PCM
cru quente (append trivial, seek O(1)) e MP3 mono 48 kbps por capitulo, que e
exatamente o arquivo que o usuario baixa em "ouvir depois".
"""
