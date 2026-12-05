"""O modelo de dados do texto falavel, e o contrato dos leitores.

Este modulo nao importa PyMuPDF, ebooklib nem coisa nenhuma pesada — de
proposito. Ele e o vocabulario comum entre o leitor (que conhece o formato) e o
resto do app (que nao deve conhecer).

## As quatro camadas, e por que sao quatro

`Document` -> `Chapter` -> `Block` -> `Sentence`. Poderiam ser duas, mas cada
nivel paga o proprio aluguel:

- **`Sentence` e a unidade de tudo.** E o que o TTS sintetiza, o que a UI
  destaca, o que o cache nomeia e onde o progresso e salvo. Um audiobook de 10 h
  que so soubesse voltar "um capitulo" seria inutilizavel.
- **`Block` existe pra pausa e pra pulo.** Fim de paragrafo pede pausa mais
  longa que fim de frase (`leitor.pausa_entre_paragrafos_ms`), e
  `kind="caption"` e o que permite pular legenda/formula sem apagar o texto.
- **`Chapter` e a unidade de navegacao e de pre-render** (`capitulos_a_frente`).

## Duas invariantes que o resto do codigo assume

1. **`Sentence.ord` e global e denso** no livro inteiro (0, 1, 2, ... sem
   buraco), nao reinicia por capitulo. E ele que vira nome de shard no cache de
   audio e valor salvo no progresso; se reiniciasse, a frase 12 do capitulo 3
   colidiria com a frase 12 do capitulo 7.
2. **`text` e o que se le, `speech` e o que se fala.** Nunca faca o TTS falar
   `text` nem a UI mostrar `speech`: a normalizacao troca "Dr." por "Doutor" e
   "1975" por "mil novecentos e setenta e cinco", e ver isso escrito na tela
   seria esquisito. Sao dois textos porque servem a dois orgaos diferentes.

## Por que existe `Linha` aqui

`Linha` e a fronteira entre a metade suja (PyMuPDF, geometria) e a metade pura
(as heuristicas do `cleaner`). O leitor de PDF converte `page.get_text("dict")`
em `list[Linha]` e para por ai; o `cleaner` recebe `list[Linha]` e nunca ve um
`fitz.Page`. E o que torna as heuristicas testaveis com um literal de tres
linhas em vez de um PDF de fixture — e heuristica sem teste barato e heuristica
que ninguem conserta depois.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol, runtime_checkable

# Sobe quando o cleaner/segmenter mudam de resultado. O cache de parse tem isto
# na chave do arquivo, entao melhorar uma heuristica invalida o cache sozinho —
# ninguem precisa lembrar de limpar nada.
#
# 2 (2026-09-25): a capitular que desce (`_capitular_da_anterior`) e o bloco de
# tipografia espacada virando `caption`. As duas mudam o TEXTO, logo mudam os
# `ord` — e o `ord` e o endereco dentro do indice do cache de audio. Sem subir
# isto, o audio ja sintetizado continuaria sendo servido para as frases erradas,
# **em silencio** (item 15). O preco de subir e re-sintetizar, que e so tempo.
#
# 3 (2026-09-25): o fim de paragrafo passou a medir a folga contra a ENTRELINHA
# DO DOCUMENTO (`cleaner._folga_tipica`) em vez de contra a altura da letra. Em
# PDF diagramado com entrelinha generosa isso muda a divisao em blocos por
# completo — `Garota Armadura` saiu de 441 blocos de ~1 linha para paragrafos de
# verdade —, e com as linhas juntas a de-hifenizacao volta a funcionar
# ("ardua-" + "mente" -> "arduamente"). Muda o texto, logo muda os `ord`.
PARSER_VERSAO = 3

TipoBloco = Literal["para", "heading", "caption"]


@dataclass(frozen=True)
class Linha:
    """Uma linha fisica de texto na pagina, com a geometria que a acompanha.

    E o que o `cleaner` recebe. Os campos geometricos sao o que separa uma
    heuristica que funciona de um `.split("\\n")`: sem `x0`/`x1` nao da pra
    detectar coluna nem linha curta (fim de paragrafo), e sem `tamanho` nao da
    pra achar titulo nem nota de rodape.
    """

    texto: str
    pagina: int
    x0: float = 0.0
    y0: float = 0.0
    x1: float = 0.0
    y1: float = 0.0
    tamanho: float = 0.0  # tamanho de fonte predominante da linha
    negrito: bool = False

    @property
    def largura(self) -> float:
        return self.x1 - self.x0

    @property
    def vazia(self) -> bool:
        return not self.texto.strip()


@dataclass(frozen=True)
class Sentence:
    """Uma frase. A unidade de sintese, de destaque, de cache e de progresso."""

    ord: int  # ordinal GLOBAL no livro (ver invariante 1 no topo do modulo)
    text: str  # o que a UI mostra e destaca
    speech: str  # o que o TTS fala (normalizado; pode diferir de `text`)
    lang: str  # "pt" | "en"
    char_start: int  # offset dentro do Block.text -> highlight na UI

    @property
    def char_end(self) -> int:
        return self.char_start + len(self.text)


@dataclass
class Block:
    """Paragrafo, cabecalho ou legenda."""

    idx: int
    kind: TipoBloco
    text: str
    sentences: list[Sentence] = field(default_factory=list)
    # Paginas de origem. Serve pro "ir para a pagina N" da UI e pra depurar
    # heuristica ("de onde veio esse lixo?"), que na pratica e o uso principal.
    pagina: int = 0

    @property
    def narravel(self) -> bool:
        """Legenda/formula so e falada se `leitor.pular_legendas` estiver off."""
        return self.kind != "caption"


@dataclass
class Chapter:
    idx: int
    title: str
    blocks: list[Block] = field(default_factory=list)

    @property
    def n_sentences(self) -> int:
        return sum(len(b.sentences) for b in self.blocks)


@dataclass
class Document:
    book_id: str
    title: str
    author: str = ""
    lang_prior: str = "pt"
    chapters: list[Chapter] = field(default_factory=list)
    parser_version: int = PARSER_VERSAO
    # Diagnostico do parse, nao conteudo: quantas linhas cada heuristica comeu.
    # Existe porque heuristica sem contador e heuristica que ninguem audita —
    # e o `dump` do M3 imprime isto justamente pra que o erro seja visivel.
    diagnostico: dict[str, int] = field(default_factory=dict)

    @property
    def n_sentences(self) -> int:
        return sum(c.n_sentences for c in self.chapters)

    def sentencas(self) -> Iterator[tuple[Chapter, Block, Sentence]]:
        """Itera `(capitulo, bloco, frase)` na ordem de leitura."""
        for cap in self.chapters:
            for bloco in cap.blocks:
                for frase in bloco.sentences:
                    yield cap, bloco, frase


@runtime_checkable
class DocumentReader(Protocol):
    """Contrato de um leitor de formato.

    `suporta` e estatico de proposito: o `registry` precisa perguntar "voce da
    conta deste arquivo?" sem instanciar nada — e instanciar o leitor de OCR
    custa carregar o Tesseract.
    """

    @staticmethod
    def suporta(caminho: Path) -> bool: ...

    def ler(self, caminho: Path, *, book_id: str = "") -> Document: ...
