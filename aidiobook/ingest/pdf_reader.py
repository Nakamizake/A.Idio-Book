"""PDF -> `Document`, via PyMuPDF.

O trabalho aqui e um so: transformar `page.get_text("dict")` em `list[Linha]` e
entregar pro `cleaner`. Toda heuristica de limpeza vive la, testada sem PDF
nenhum; este modulo so lida com o que exige a biblioteca aberta — geometria,
tamanho de fonte, indice e metadados.

## Por que `get_text("dict")` e nao `get_text()`

`get_text()` devolve uma string com `\\n`, e joga fora exatamente o que as
heuristicas precisam: onde a linha comeca (coluna, recuo), onde termina (linha
curta = fim de paragrafo) e de que tamanho e a fonte (titulo, nota de rodape).
Com a string crua da pra fazer `split`, e o resultado e o audiobook que fala
"pagina 47" no meio da frase.

## O limite honesto deste leitor

Ele extrai a **camada de texto** do PDF. Livro classificado como `scan` nao tem
camada de texto nenhuma, e nao ha limpeza que conserte isso — sai um `Document`
vazio, de proposito, e quem resolve e o modulo de OCR do M8. O `registry` ja
sabe disso e nao manda `scan` pra ca quando o OCR esta instalado.
"""

from __future__ import annotations

import logging
from pathlib import Path

from aidiobook.ingest import cleaner, montagem
from aidiobook.ingest.base import Document, Linha

log = logging.getLogger(__name__)

EXTENSOES = (".pdf",)

# Tipo de bloco do PyMuPDF: 0 = texto, 1 = imagem. So o 0 interessa aqui.
_BLOCO_DE_TEXTO = 0
# Bit 2**4 das flags de span = negrito, na convencao do MuPDF.
_FLAG_NEGRITO = 1 << 4


class PdfReader:
    """Leitor de PDF. Ver `base.DocumentReader`."""

    @staticmethod
    def suporta(caminho: Path) -> bool:
        return caminho.suffix.lower() in EXTENSOES

    def ler(
        self,
        caminho: Path,
        *,
        book_id: str = "",
        pronuncias: tuple[tuple[str, str], ...] = (),
    ) -> Document:
        import fitz

        from aidiobook.library import classifier, metadata

        # O mesmo ruido de C que polui o scan polui o dump. Ver o docstring da
        # funcao: PDF quebrado continua sendo reportado com nome no log.
        classifier.calar_mupdf(fitz)

        with fitz.open(caminho) as doc:
            if doc.needs_pass:
                log.warning("%s esta protegido por senha", caminho.name)
                return Document(book_id=book_id, title=caminho.stem)

            titulo, autor = metadata.de_documento(doc, caminho)
            linhas, largura, recuperados = _linhas_do_documento(doc)
            toc = indice(doc)

        diag = {"linhas_cruas": len(linhas), "paginas": max((ln.pagina for ln in linhas), default=0) + 1}
        if recuperados:
            # Diagnostico, nao enfeite: o `dump` imprime isto, e e o que diz que o
            # texto deste livro veio do glifo e nao da tabela de letras do PDF.
            diag["glifos_recuperados"] = recuperados
        blocos = cleaner.limpar(linhas, largura_pagina=largura, diagnostico=diag)
        if not blocos:
            log.warning("%s nao tem camada de texto utilizavel (scan?)", caminho.name)

        return montagem.montar(
            blocos,
            book_id=book_id,
            titulo=titulo,
            autor=autor,
            toc=toc,
            pronuncias=pronuncias,
            diagnostico=diag,
        )


def _linhas_do_documento(doc) -> tuple[list[Linha], float, int]:  # noqa: ANN001 - fitz.Document
    """`(linhas, largura, glifos_recuperados)`.

    `glifos.dict_da_pagina` e nao `get_text("dict")`: e o que recupera as letras
    dos PDFs cuja fonte nao diz qual letra e cada simbolo (os quadrados da pasta
    "Classicos", 2026-10-25). Pagina sem esse defeito sai identica ao
    `get_text("dict")` — ver o topo de `library/glifos.py`.
    """
    from aidiobook.library import glifos

    traduz = glifos.Decodificador(doc)
    linhas: list[Linha] = []
    largura = 0.0
    recuperados = 0
    for numero in range(doc.page_count):
        try:
            pagina = doc.load_page(numero)
            dados, trocados = traduz.dict_da_pagina(pagina)
        except Exception as erro:  # noqa: BLE001 - uma pagina ruim nao para o livro
            log.debug("pagina %d ilegivel em %s: %s", numero, doc.name, erro)
            continue
        recuperados += trocados
        largura = max(largura, float(dados.get("width") or pagina.rect.width))
        linhas.extend(linhas_da_pagina(dados, numero))
    return linhas, largura, recuperados


def linhas_da_pagina(dados: dict, numero: int) -> list[Linha]:
    """Publica de proposito: o `ocr_reader` reusa isto nas paginas que JA tem
    camada de texto, pra nao existirem duas conversoes `dict` -> `Linha`."""
    saida: list[Linha] = []
    for bloco in dados.get("blocks", ()):
        if bloco.get("type", _BLOCO_DE_TEXTO) != _BLOCO_DE_TEXTO:
            continue
        for linha in bloco.get("lines", ()):
            spans = linha.get("spans", ())
            texto = "".join(s.get("text", "") for s in spans)
            if not texto.strip():
                continue
            x0, y0, x1, y1 = linha.get("bbox", (0.0, 0.0, 0.0, 0.0))
            saida.append(
                Linha(
                    texto=texto,
                    pagina=numero,
                    x0=float(x0),
                    y0=float(y0),
                    x1=float(x1),
                    y1=float(y1),
                    tamanho=_tamanho_dominante(spans),
                    negrito=any(int(s.get("flags", 0)) & _FLAG_NEGRITO for s in spans),
                )
            )
    return saida


def _tamanho_dominante(spans) -> float:  # noqa: ANN001 - lista de dicts do MuPDF
    """Tamanho de fonte do span mais LONGO da linha, nao a media.

    A media mente onde mais importa: uma linha de corpo que comeca com uma
    capitular de 40pt teria media inflada e viraria "titulo". O span mais longo
    e o corpo da linha em qualquer caso realista.
    """
    melhor = 0.0
    maior = -1
    for s in spans:
        n = len(s.get("text", ""))
        if n > maior:
            maior = n
            melhor = float(s.get("size", 0.0) or 0.0)
    return melhor


def indice(doc) -> list[tuple[str, int]]:  # noqa: ANN001 - fitz.Document
    """`doc.get_toc()` -> `[(titulo, pagina 0-based)]`, so o nivel 1.

    So o nivel 1 porque o indice de livro tecnico desce a 1.2.3.4 e viraria
    centenas de "capitulos" de tres paragrafos cada — a lista de capitulos da
    UI (e o pre-render de `capitulos_a_frente`) presume unidade de leitura, nao
    unidade de numeracao.
    """
    try:
        bruto = doc.get_toc(simple=True) or []
    except Exception as erro:  # noqa: BLE001
        log.debug("sem indice: %s", erro)
        return []
    return [
        (str(titulo), int(pagina) - 1)
        for nivel, titulo, pagina in bruto
        if int(nivel) == 1 and int(pagina) > 0
    ]
