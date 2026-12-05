"""EPUB -> `Document`. O formato que ja vem resolvido.

O EPUB e HTML: o `<p>` ja e o paragrafo, o `<h1>` ja e o titulo, e o indice
esta no proprio arquivo. Nada de coluna, cabecalho repetido, numero de pagina
ou palavra partida por hifen — os nove problemas do `cleaner` simplesmente nao
existem aqui. Ele so tem 2 EPUBs no acervo, mas **vale sugerir converter os
PDFs de prosa que tenham versao EPUB**: e o caminho de maior qualidade de
audiobook por uma distancia grande, e nao custa nada em CPU.

Este leitor e opcional: sem `ebooklib` instalado, `suporta()` devolve `False` e
o `registry` simplesmente nao o oferece. E o mesmo padrao do modulo de OCR —
capacidade ausente vira funcionalidade ausente, nunca crash.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

from aidiobook.ingest import cleaner, montagem
from aidiobook.ingest.base import Block, Document

log = logging.getLogger(__name__)

EXTENSOES = (".epub",)

# Tags cujo conteudo nunca e narracao.
_IGNORAR = ("script", "style", "head", "nav", "svg")
# Tags que viram bloco. `div` fica de fora de proposito: EPUB mal feito aninha
# div dentro de div e o texto sairia duplicado, um nivel por vez.
_BLOCO = ("p", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "li", "figcaption")
_TITULO = {"h1", "h2", "h3", "h4", "h5", "h6"}
_LEGENDA = {"figcaption"}

_ESPACOS = re.compile(r"\s+")


def disponivel() -> bool:
    """`ebooklib` + `beautifulsoup4` instalados?"""
    try:
        import bs4  # noqa: F401
        import ebooklib  # noqa: F401
    except ImportError:
        return False
    return True


class EpubReader:
    """Leitor de EPUB. Ver `base.DocumentReader`."""

    @staticmethod
    def suporta(caminho: Path) -> bool:
        return caminho.suffix.lower() in EXTENSOES and disponivel()

    def ler(
        self,
        caminho: Path,
        *,
        book_id: str = "",
        pronuncias: tuple[tuple[str, str], ...] = (),
    ) -> Document:
        import ebooklib
        from ebooklib import epub

        from aidiobook.library import metadata

        livro = epub.read_epub(str(caminho))
        titulo = metadata.limpar_titulo(_meta(livro, "title")) or metadata.titulo_de_arquivo(
            caminho
        )
        autor = metadata.limpar_autor(_meta(livro, "creator"))

        blocos: list[Block] = []
        # `get_items_of_type(ITEM_DOCUMENT)` nao respeita a ordem de leitura; a
        # spine respeita. Ler fora de ordem embaralharia os capitulos do livro.
        for id_item, _linear in livro.spine:
            item = livro.get_item_with_id(id_item)
            if item is None or item.get_type() != ebooklib.ITEM_DOCUMENT:
                continue
            blocos.extend(_blocos_do_html(item.get_content(), len(blocos)))

        diag = {"itens_spine": len(livro.spine), "blocos": len(blocos)}
        return montagem.montar(
            blocos,
            book_id=book_id,
            titulo=titulo,
            autor=autor,
            pronuncias=pronuncias,
            diagnostico=diag,
        )


def _meta(livro, campo: str) -> str:  # noqa: ANN001 - epub.EpubBook
    try:
        valores = livro.get_metadata("DC", campo)
    except Exception:  # noqa: BLE001
        return ""
    return str(valores[0][0]) if valores else ""


def _blocos_do_html(html: bytes, base: int) -> list[Block]:
    from bs4 import BeautifulSoup

    sopa = BeautifulSoup(html, "html.parser")
    for tag in sopa.find_all(_IGNORAR):
        tag.decompose()

    blocos: list[Block] = []
    for tag in sopa.find_all(_BLOCO):
        # Bloco dentro de bloco (um <p> dentro de um <blockquote>) sairia duas
        # vezes. So o mais interno conta.
        if tag.find(_BLOCO):
            continue
        texto = cleaner.normalizar_unicode(_ESPACOS.sub(" ", tag.get_text(" ")).strip())
        if not texto:
            continue
        if tag.name in _TITULO:
            kind = "heading"
        elif tag.name in _LEGENDA:
            kind = "caption"
        else:
            kind = cleaner.classificar_bloco(texto, tamanho=0.0, tamanho_corpo=0.0)
        blocos.append(Block(idx=base + len(blocos), kind=kind, text=texto))
    return blocos
