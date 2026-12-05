"""`list[Block]` -> `Document`: capitulos, frases, idioma e fala.

Existe como modulo separado porque os tres leitores (PDF, EPUB, TXT) chegam ao
mesmo ponto por caminhos diferentes — um lutando com geometria, outro com HTML,
outro com nada — e dali pra frente o trabalho e identico. Sem isto, a
segmentacao seria copiada tres vezes e divergiria na primeira correcao.

`base.py` seria o lugar obvio, mas ele e deliberadamente sem dependencia: e o
vocabulario comum, importado por todo mundo. Quem importa `segmenter`,
`language` e `normalize` e este modulo.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

from aidiobook.ingest import language, normalize, segmenter
from aidiobook.ingest.base import Block, Chapter, Document, Sentence

log = logging.getLogger(__name__)

# Quantos blocos entram na amostra do prior de idioma. 60 paragrafos e mais que
# os 20k chars que o `language` corta, e evita ler o livro inteiro so pra isso.
BLOCOS_DA_AMOSTRA = 60


def montar(
    blocos: Sequence[Block],
    *,
    book_id: str,
    titulo: str,
    autor: str = "",
    toc: Sequence[tuple[str, int]] | None = None,
    pronuncias: tuple[tuple[str, str], ...] = (),
    diagnostico: dict[str, int] | None = None,
) -> Document:
    """Monta o `Document`. `toc` = `[(titulo, pagina)]` quando o formato tem indice."""
    diag = dict(diagnostico or {})
    prior = language.prior_do_livro(_amostra(blocos))

    capitulos = _em_capitulos(blocos, toc)
    ordinal = 0
    for cap in capitulos:
        for bloco in cap.blocks:
            # Idioma por BLOCO, nao por frase: uma frase curta em ingles dentro
            # de um paragrafo portugues nao deve trocar a voz no meio dele.
            # Ver `language.idioma_do_paragrafo`.
            lang = language.idioma_do_paragrafo(bloco.text, prior)
            for char_start, texto in segmenter.segmentar(bloco.text):
                bloco.sentences.append(
                    Sentence(
                        ord=ordinal,
                        text=texto,
                        speech=normalize.normalizar(texto, lang=lang, pronuncias=pronuncias),
                        lang=lang,
                        char_start=char_start,
                    )
                )
                ordinal += 1

    diag["capitulos"] = len(capitulos)
    diag["frases"] = ordinal
    return Document(
        book_id=book_id,
        title=titulo,
        author=autor,
        lang_prior=prior,
        chapters=capitulos,
        diagnostico=diag,
    )


def _amostra(blocos: Sequence[Block]) -> str:
    return " ".join(b.text for b in blocos[:BLOCOS_DA_AMOSTRA] if b.kind == "para")


def _em_capitulos(
    blocos: Sequence[Block], toc: Sequence[tuple[str, int]] | None
) -> list[Chapter]:
    """Agrupa blocos em capitulos, pelo indice do arquivo ou pelos headings.

    O indice do proprio arquivo (`doc.get_toc()` no PDF, o `.opf` no EPUB) e
    sempre melhor que qualquer heuristica — foi escrito por quem diagramou o
    livro. Os headings so entram quando ele nao existe, que no acervo dele e a
    maioria dos PDFs de romance escaneado.
    """
    if not blocos:
        return []
    if toc:
        capitulos = _por_toc(blocos, toc)
        if capitulos:
            return capitulos
    return _por_heading(blocos)


def _por_toc(blocos: Sequence[Block], toc: Sequence[tuple[str, int]]) -> list[Chapter]:
    marcos = sorted((pagina, titulo) for titulo, pagina in toc if pagina > 0)
    if not marcos:
        return []

    capitulos: list[Chapter] = []
    # Tudo que vem antes do primeiro marco (rosto, dedicatoria, epigrafe) vira
    # um capitulo 0 em vez de ser jogado fora: e texto do livro, e ha quem ouca.
    inicio = marcos[0][0]
    abertura = [b for b in blocos if b.pagina < inicio]
    if abertura:
        capitulos.append(Chapter(idx=0, title="Inicio", blocks=list(abertura)))

    for i, (pagina, titulo) in enumerate(marcos):
        fim = marcos[i + 1][0] if i + 1 < len(marcos) else None
        do_capitulo = [
            b for b in blocos if b.pagina >= pagina and (fim is None or b.pagina < fim)
        ]
        if not do_capitulo:
            continue
        capitulos.append(
            Chapter(idx=len(capitulos), title=titulo.strip() or f"Capitulo {i + 1}",
                    blocks=do_capitulo)
        )
    return capitulos


# Titulo de capitulo acima disto e paragrafo que virou heading por engano —
# nao vale a pena concatenar mais.
_MAX_TITULO = 80


def _por_heading(blocos: Sequence[Block]) -> list[Chapter]:
    capitulos: list[Chapter] = []
    atual = Chapter(idx=0, title="")
    # `tem_corpo` e o que decide, e NAO `atual.blocks`: o proprio heading ja
    # esta em `blocks`, entao a lista nunca esta vazia depois do primeiro. Um
    # titulo de duas linhas ("CAPITULO IV" / "A Casa Vazia") abriria um capitulo
    # sem uma frase dentro, e a lista da UI encheria de entrada morta.
    tem_corpo = False

    for bloco in blocos:
        if bloco.kind != "heading":
            tem_corpo = True
        elif tem_corpo:
            capitulos.append(atual)
            atual = Chapter(idx=len(capitulos), title=bloco.text.strip())
            tem_corpo = False
        elif not atual.title:
            atual.title = bloco.text.strip()
        elif len(atual.title) + len(bloco.text) < _MAX_TITULO:
            # Heading seguido de heading sem corpo entre eles: e o mesmo titulo,
            # quebrado em duas linhas pela diagramacao.
            atual.title = f"{atual.title} — {bloco.text.strip()}"
        atual.blocks.append(bloco)

    if atual.blocks:
        capitulos.append(atual)

    for cap in capitulos:
        if not cap.title:
            cap.title = f"Parte {cap.idx + 1}" if len(capitulos) > 1 else "Livro"
    return capitulos
