"""Biblioteca — descobrir, classificar e catalogar os arquivos de livro.

- `scanner.py`     varre as pastas com filtro de extensao na origem, lista de
                   pastas ignoradas e incremental por (path, size, mtime).
                   Com 16k arquivos no acervo, varrer ingenuamente a cada boot
                   e inaceitavel.
- `classifier.py`  **essencial, nao enfeite**: prosa / scan / imagem / tecnico,
                   por caracteres realmente extraidos por pagina (PyMuPDF), num
                   sniff barato de 5 paginas espalhadas pelo miolo. Sem isso a
                   UI mostra 545 itens onde ~80 servem.
- `catalog.py`     SQLite. Blocos e frases NAO vao pro banco (dezenas de
                   milhares de linhas por livro) — ficam no cache de parse.
- `metadata.py`    titulo/autor/capa (thumbnail PNG).
"""
