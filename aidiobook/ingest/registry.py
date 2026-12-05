"""Qual leitor atende este arquivo? — incluindo os que podem nem existir.

Mesmo padrao do `make_tts` da LucyChan, estendido pra **capacidade opcional**:
a lista de leitores nao e fixa no codigo, ela depende do que esta instalado na
maquina. Dois casos reais:

- **OCR (M8).** Vem em instalador separado. Com `modules/ocr/` presente, o
  `OcrPdfReader` entra na lista e passa a atender os PDFs classificados como
  `scan`; sem ele, esses livros so aparecem etiquetados. Ele nao configura
  nada: instalar o modulo liga a capacidade.
- **EPUB.** Depende de `ebooklib`, que pode nao estar no ambiente.

A regra em ambos: **capacidade ausente vira funcionalidade ausente, nunca
crash.** Um `ImportError` na tela de um nao-desenvolvedor e um app quebrado.
"""

from __future__ import annotations

import logging
from pathlib import Path

from aidiobook.ingest import cache
from aidiobook.ingest.base import Document, DocumentReader
from aidiobook.ingest.epub_reader import EpubReader
from aidiobook.ingest.pdf_reader import PdfReader
from aidiobook.ingest.txt_reader import TxtReader
from aidiobook.paths import ocr_disponivel

log = logging.getLogger(__name__)


def _leitor_de_ocr() -> DocumentReader | None:
    """O leitor de OCR, se o modulo do M8 estiver instalado."""
    if not ocr_disponivel():
        return None
    try:
        from aidiobook.ingest import ocr_reader
    except ImportError as erro:
        # `modules/ocr/` existe mas o codigo nao: instalacao pela metade. Vale
        # um aviso no log, nao uma excecao — o resto do app funciona.
        log.warning("modulo de OCR presente mas nao carregou: %s", erro)
        return None
    if not ocr_reader.disponivel():
        # A outra metade da instalacao pela metade: a pasta esta la e o binario
        # (ou o `pytesseract`) nao. Sem esta checagem o livro `scan` iria pro
        # leitor de OCR e voltaria VAZIO, sem ninguem saber por que.
        log.warning("modulo de OCR incompleto: falta o binario ou o pytesseract")
        return None
    return ocr_reader.OcrPdfReader()


def leitores(*, para_scan: bool = False) -> list[DocumentReader]:
    """Leitores disponiveis, na ordem de preferencia.

    `para_scan=True` significa "este livro foi classificado como `scan`": o
    PyMuPDF nao vai achar camada de texto nenhuma nele, entao o leitor de OCR
    vem primeiro. Sem OCR instalado a lista e a mesma de sempre, e o resultado
    e um `Document` vazio — que e a resposta honesta, e e o que a etiqueta
    "precisa de OCR" da UI ja avisava.
    """
    lista: list[DocumentReader] = []
    ocr = _leitor_de_ocr()
    if ocr is not None and para_scan:
        lista.append(ocr)
    lista.extend([PdfReader(), EpubReader(), TxtReader()])
    return lista


def make_reader(caminho: Path, *, classe: str = "") -> DocumentReader | None:
    """O leitor que atende `caminho`, ou `None`.

    `classe` e o veredito do M2 (`prosa`/`tecnico`/`scan`/...). Ele nao decide
    se o livro pode ser lido — decide **por qual caminho**, e so isso. Um erro
    de classificacao nao pode impedir a leitura de um arquivo que o usuario
    pediu explicitamente pra abrir.
    """
    for leitor in leitores(para_scan=classe == "scan"):
        if leitor.suporta(caminho):
            return leitor
    log.warning("nenhum leitor para %s", caminho.name)
    return None


def abrir(
    caminho: Path,
    *,
    book_id: str = "",
    classe: str = "",
    usar_cache: bool = True,
    pronuncias: tuple[tuple[str, str], ...] = (),
    raiz_cache: Path | None = None,
) -> Document | None:
    """Abre um livro: cache -> leitor -> cache. E a porta de entrada do `ingest`.

    Todo mundo de fora (a CLI, o player, a UI) chama isto e nao precisa saber
    que existem leitores, nem cache, nem versao de parser.

    Sem `book_id` nao ha cache possivel (a chave e ele), e o livro e reparseado
    toda vez — que e o certo pro `dump` de um arquivo avulso.
    """
    if usar_cache and book_id:
        guardado = cache.ler(book_id, raiz=raiz_cache, pronuncias=pronuncias)
        if guardado is not None:
            log.debug("cache de parse usado para %s", caminho.name)
            return guardado

    leitor = make_reader(caminho, classe=classe)
    if leitor is None:
        return None

    doc = leitor.ler(caminho, book_id=book_id, pronuncias=pronuncias)
    if usar_cache and book_id and doc.n_sentences:
        cache.gravar(doc, raiz=raiz_cache, e_de_ocr=classe == "scan")
    return doc


def extensoes_suportadas() -> tuple[str, ...]:
    """Extensoes que algum leitor disponivel atende. Usado pela UI e pelo scan."""
    from aidiobook.ingest import epub_reader, pdf_reader, txt_reader

    exts = list(pdf_reader.EXTENSOES + txt_reader.EXTENSOES)
    if epub_reader.disponivel():
        exts.extend(epub_reader.EXTENSOES)
    return tuple(exts)
