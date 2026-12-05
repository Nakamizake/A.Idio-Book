"""Ingest — de arquivo para documento falavel.

- `base.py`      `Protocol DocumentReader` + `Document/Chapter/Block/Sentence`.
- `registry.py`  fabrica por extensao, **e descoberta de capacidade opcional**:
                 se `modules/ocr/` existe, o `OcrPdfReader` entra na lista e
                 passa a atender os PDFs classificados como `scan`.
- `cleaner.py`   **o ponto mais critico**. PDF cru e insuportavel de ouvir: fala
                 "pagina 47", repete o titulo a cada pagina, le "co-/racao" como
                 duas palavras e trata cada quebra de linha como fim de frase.
                 As 9 heuristicas estao especificadas no PLANO.md §2 — a que
                 mais melhora a naturalidade e o refluxo de paragrafo.
- `language.py`  lingua-py restrito a {pt, en}: prior do livro + override por
                 paragrafo, pra citacao em ingles nao trocar a voz a cada linha.
- `normalize.py` pre-TTS. Vai em `Sentence.speech`, mantendo `Sentence.text`
                 intacto pro highlight na tela.
- `cache.py`     `Document` -> JSON.gz, chaveado por `parser_version`.
                 ATENCAO: pra livro OCRado esta e a UNICA copia do texto.
"""
