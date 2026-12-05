"""Titulo, autor e capa de um livro.

Duas decisoes que economizam frustracao depois:

1. **Metadado de PDF e lixo com frequencia.** Titulo costuma ser
   "Microsoft Word - doc1.doc", "untitled" ou o nome do arquivo de origem do
   diagramador; autor costuma ser o nome do programa ou de quem escaneou. Por
   isso todo campo passa por um filtro antes de ser aceito, e o nome do
   arquivo e o fallback — no acervo dele o nome do arquivo e quase sempre o
   melhor titulo que existe.

2. **Autor nao e adivinhado do nome do arquivo.** Daria pra tentar quebrar
   "Doze Horas de Terror - Marcos Rey" em titulo/autor, mas a mesma regra
   transformaria "Rapid Prototyping - Theory and Practice" num autor chamado
   "Theory and Practice". Campo vazio e honesto; campo errado poe lixo na tela
   e ele nao tem como saber de onde veio.

A capa e gerada **sob demanda**, nunca durante o scan — ver `capa()`.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

log = logging.getLogger(__name__)

# Titulos que sao ruido de ferramenta, nao titulo de livro.
_TITULO_LIXO = re.compile(
    r"^(untitled|sem\s*t[ií]tulo|microsoft\s+word|documento?\d*|doc\d*|"
    r"pdf\d*|scan\d*|digitalizar\d*|page\s*\d+|capa|book\d*|final|novo)\b",
    re.IGNORECASE,
)

# Autores que sao o programa que gerou o PDF, ou o digitalizador.
_AUTOR_LIXO = re.compile(
    r"(adobe|acrobat|microsoft|word|pscript|distiller|ghostscript|scansnap|"
    r"abbyy|finereader|calibre|writer|latex|pdftex|unknown|desconhecido|"
    r"administrador|administrator|user|usu[aá]rio|admin|owner|propriet[aá]rio)",
    re.IGNORECASE,
)

# Titulo de ABA DE NAVEGADOR, nao de livro: o PDF foi salvo pela pagina de
# download e herdou o titulo dela. Vistos no acervo: "Security check |
# SpringerLink" e "..._Free high-speed download | Baidu". A barra vertical e o
# sinal — titulo de livro de verdade nao tem "|", enquanto <title> de site quase
# sempre tem.
_TITULO_DE_PAGINA = re.compile(
    r"\|\s*\S|^\s*(security check|redirecting|access denied|just a moment|"
    r"sign in|log in|404|page not found)\b",
    re.IGNORECASE,
)

# "1-A Queda dos Anjos", "01. Titulo", "003 - Titulo" -> tira a numeracao de
# serie. Exige separador: "1984" continua sendo "1984".
_NUMERACAO = re.compile(r"^\s*\d{1,3}\s*[-–—._)\]]\s*")

# Convencao de nome dos PDFs baixados da Springer: "2015_Book_LinearAlgebra".
# Sao 60+ livros no acervo dele, e sem tratar isso a biblioteca fica com uma
# coluna de "2015 Book LinearAlgebra" — o ano e a palavra "Book" ocupando o
# comeco de todo titulo, que e justo onde o olho procura o nome.
_SPRINGER = re.compile(r"^\s*(\d{4})[_\s]+Book[_\s]+(.+)$", re.IGNORECASE)

# Quebra CamelCase: "LinearAlgebra" -> "Linear Algebra". O segundo ramo trata
# sigla seguida de palavra ("AFirstIntro" -> "A First Intro").
_CAMELO = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")

_ESPACOS = re.compile(r"\s{2,}")
_MIN_TITULO = 3


def titulo_de_arquivo(caminho: Path) -> str:
    """Titulo derivado do nome do arquivo. Sempre devolve algo nao-vazio."""
    nome = _NUMERACAO.sub("", caminho.stem)
    springer = _SPRINGER.match(nome)
    if springer:
        # So aqui a quebra de CamelCase e segura: e uma convencao conhecida de
        # um editor. Aplicar isso a nome de arquivo qualquer estragaria titulo
        # legitimo que mistura maiuscula ("iPhone", "eBook", "McCarthy").
        nome = _CAMELO.sub(" ", springer.group(2).replace("_", " "))
    nome = nome.replace("_", " ").strip()
    nome = _ESPACOS.sub(" ", nome)
    return nome or caminho.stem or caminho.name


def limpar_titulo(bruto: str) -> str:
    """Titulo de metadado se prestar; `""` se for lixo de ferramenta."""
    t = _ESPACOS.sub(" ", (bruto or "").replace("\x00", "").strip())
    # "(Microsoft Word - Serie Vaga-lume...)": o mesmo lixo de sempre, so que
    # entre parenteses. Tirar a pontuacao da borda antes de testar evita ter
    # que repetir cada padrao com e sem delimitador.
    nu = t.strip("()[]{}<>\"'“”‘’ \t-–—")
    if len(nu) < _MIN_TITULO or _TITULO_LIXO.match(nu) or _TITULO_DE_PAGINA.search(nu):
        return ""
    # Titulo que e so o nome de um arquivo ("algo.indd", "miolo.pdf").
    if re.fullmatch(r"[\w\-. ]+\.(pdf|doc|docx|indd|qxd|txt|rtf)", t, re.IGNORECASE):
        return ""
    return t


def limpar_autor(bruto: str) -> str:
    """Autor de metadado se prestar; `""` se for o programa ou o digitalizador."""
    a = _ESPACOS.sub(" ", (bruto or "").replace("\x00", "").strip())
    if len(a) < _MIN_TITULO or _AUTOR_LIXO.search(a):
        return ""
    # Um "autor" muito longo e quase sempre a ficha catalografica inteira.
    return a if len(a) <= 120 else ""


def de_documento(doc, caminho: Path) -> tuple[str, str]:  # noqa: ANN001 - fitz.Document
    """`(titulo, autor)` de um `fitz.Document` ja aberto.

    Recebe o documento aberto de proposito: o classificador ja abriu o PDF, e
    abrir de novo custaria um segundo seek em 545 arquivos numa pasta de rede.
    """
    try:
        meta = doc.metadata or {}
    except Exception:  # noqa: BLE001
        meta = {}
    titulo = limpar_titulo(meta.get("title", "")) or titulo_de_arquivo(caminho)
    return titulo, limpar_autor(meta.get("author", ""))


def capa(caminho: Path, destino: Path, largura: int = 240) -> Path | None:
    """Renderiza a 1a pagina como PNG. Devolve `None` se nao der.

    **Chame sob demanda, nunca durante o scan.** Gerar 545 miniaturas custa
    minutos e escreve dezenas de MB pra imagens que, na pratica, quase nenhuma
    sera vista: a UI mostra ~80 livros e ele rola por uns poucos. A tela da
    biblioteca (M6) pede a capa quando o item entra em cena.

    Usa o pixmap do PyMuPDF direto — sem Pillow, uma dependencia a menos no
    instalador.
    """
    try:
        import fitz
    except ImportError:  # pragma: no cover
        return None

    try:
        with fitz.open(caminho) as doc:
            if doc.page_count == 0 or doc.needs_pass:
                return None
            pagina = doc.load_page(0)
            escala = largura / pagina.rect.width if pagina.rect.width else 1.0
            pix = pagina.get_pixmap(matrix=fitz.Matrix(escala, escala), alpha=False)
            destino.parent.mkdir(parents=True, exist_ok=True)
            pix.save(destino)
    except Exception as erro:  # noqa: BLE001
        log.debug("sem capa para %s: %s", caminho.name, erro)
        return None
    return destino
