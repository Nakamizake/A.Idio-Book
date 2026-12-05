"""Texto de PDF cuja fonte nao diz qual letra e cada simbolo.

## O defeito (medido em 2026-10-25, pasta "Classicos" dele)

8 de 26 PDFs da pasta saiam como quadrados — um por caractere, todos os
capitulos. Todos com a mesma origem: Word -> driver PostScript do Windows ->
Ghostscript 7.05/8.0. Esse caminho embute a fonte TrueType como subconjunto,
**renumera os caracteres em sequencia** (1, 2, 3...) e nao grava nem
`/ToUnicode` nem `/Encoding`. O PDF desenha certo, mas nao diz mais que o
codigo 2 e um "I": o PyMuPDF entrega o codigo cru, `\\x02`, e a tela pinta
um quadrado. Nao e defeito do nosso parser — e informacao que o arquivo nao tem.

## Por que da pra recuperar mesmo assim

Duas coisas sobreviveram dentro do arquivo:

1. A fonte embutida guarda a sua tabela `cmap`: **codigo -> ID do glifo**.
2. O subconjunto preservou os **IDs originais dos glifos**, e as fontes do
   Windows (Times New Roman, Arial, Book Antiqua...) seguem nos 258 primeiros
   a ordem-padrao do Macintosh: 3 e o espaco, 36 o "A", 68 o "a", 116 o "i"
   agudo. Na Iliada, os codigos 2-6 vao pros glifos 44, 79, 116, 68, 71 —
   "I", "l", "i", "a", "d".

Codigo -> glifo -> letra. E deterministico: nao e OCR nem palpite.

## O espaco que o MuPDF inventa

Em linha justificada, o Word nao desenha o espaco: posiciona cada palavra. O
MuPDF ve o vao e **insere um U+0020** — o mesmo valor do codigo 32, que nessas
fontes e outro glifo qualquer. Traduzir todo `' '` pela tabela dava
"cegaba2los2ojos"; nao traduzir nenhum perdia o codigo 32 de verdade. Largura
nao separa os dois (27 erros em 1.455, o espacamento da justificacao distorce
tudo). O que separa e extrair a pagina DE NOVO com `TEXT_INHIBIT_SPACES`: o
que so existe na primeira extracao e o espaco inventado. Conferido contra o
glifo realmente desenhado: 22.771 posicoes, zero diferenca no texto.

## ⚠️ NAO use `page.get_texttrace()` aqui

Foi a primeira versao, e e o caminho obvio — o trace da o ID do glifo de cada
caractere desenhado. Ele **derrubou o processo**: no PyMuPDF 1.28 sobre Python
3.11, cada chamada tira uma referencia do `None` e nunca devolve (medido: -1000
a cada 1.000 chamadas, sem estabilizar). Depois de umas mil e poucas paginas o
contador zera e o interpretador aborta com "deallocating None" — sem excecao,
sem log, o app simplesmente some. `get_text("dict")`, `"rawdict"` e
`extract_font` foram medidos do mesmo jeito e sao estaveis.

## Qual fonte conta como quebrada (e por que nao basta "sem `/ToUnicode`")

TrueType, sem `/ToUnicode`, sem `/Encoding` **e com `/FirstChar` abaixo de 32**.
O ultimo criterio e a assinatura do defeito: o Ghostscript renumera a partir
do codigo 1, e sao esses codigos baixos que viram os quadrados. Sem ele, a
Wingdings do indice do Hamlet — fonte de SIMBOLOS, sem tabela de letras mas
com codigos normais, e que nao segue a ordem-padrao — virava "ò Hamlet": um
livro que estava bom mudando de texto. Medido no acervo dele, 2026-10-25.

## A regra que protege o resto do acervo

Pagina sem fonte quebrada segue **exatamente** o caminho de antes
(`get_text("dict")`). Isso nao e otimizacao: o texto dos outros 500 livros nao
pode mudar nem um byte, porque o `ord` de cada frase e o endereco do audio ja
sintetizado (item 15). Mudar o texto de um livro que estava bom jogaria o
audio dele no lugar errado, em silencio.
"""

from __future__ import annotations

import logging
import struct

log = logging.getLogger(__name__)

# Ordem-padrao Macintosh: o glifo N da fonte -> o texto dele. `None` = glifo sem
# texto (.notdef, .null, o retorno de carro, a maca da Apple). E a tabela do
# formato 1 do `post` do TrueType; fontes com `post` formato 3 (as destes PDFs)
# perderam os NOMES, mas nao a ORDEM.
GLIFOS_MAC: tuple[str | None, ...] = (
    *(None, None, None, " "),
    *"!\"#$%&'()*+,-./0123456789:;<=>?@ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_`abcdefghijklmnopqrstuvwxyz{|}~",
    *"ÄÅÇÉÑÖÜáàâäãåçéèêëíìîïñóòôöõúùûü†°¢£§•¶ß®©™´¨≠ÆØ∞±≤≥¥µ∂∑∏π∫ªºΩæø¿¡¬√ƒ≈∆«»…",
    " ",
    *"ÀÃÕŒœ–—“”‘’÷◊ÿŸ⁄¤‹›",
    "fi",
    "fl",
    *"‡·‚„‰ÂÊÁËÈÍÎÏÌÓÔ",
    None,  # a maca da Apple: nao e texto
    *"ÒÚÛÙı",
    *"ˆ˜¯˘˙˚¸˝˛ˇ",
    *"ŁłŠšŽž¦ÐðÝýÞþ−×¹²³½¼¾₣ĞğİŞşĆćČčđ",
)
if len(GLIFOS_MAC) != 258:  # pragma: no cover - a tabela e um formato fechado
    raise RuntimeError(f"GLIFOS_MAC tem {len(GLIFOS_MAC)} entradas, o formato tem 258")

# Trava de plausibilidade: so aceita a decodificacao se o resultado tiver cara
# de idioma. Fonte que NAO segue a ordem-padrao produziria "letras" tambem, so
# que sem sentido — e narrar sopa de letras e pior do que avisar que o livro
# nao da pra ler. Vogais/letras em portugues, espanhol e ingles ficam entre
# ~0,38 e ~0,48; a faixa e larga de proposito, pra pegar so o absurdo.
VOGAIS = frozenset("aeiouáàâãéêíóôõúüyAEIOUÁÀÂÃÉÊÍÓÔÕÚÜY")
VOGAIS_MIN = 0.25
VOGAIS_MAX = 0.65
# Abaixo disto a pagina nao tem letra suficiente pra julgar (folha de rosto,
# numero de pagina sozinho). Ai a decodificacao vale sem julgamento.
LETRAS_PARA_JULGAR = 40

# As duas extracoes saem do mesmo device do MuPDF; o arredondamento e folga
# que nao custa nada.
_CASAS = 1

_TIPO_TRUETYPE = "TrueType"
_BLOCO_DE_TEXTO = 0
# A plataforma (3,0) e "Windows, simbolica": os codigos vivem em 0xF000+codigo.
_BASE_SIMBOLICA = 0xF000
# Ver "Qual fonte conta como quebrada" no topo.
_PRIMEIRO_CODIGO_IMPRIMIVEL = 32


def letra_do_glifo(gid: int) -> str | None:
    """O texto do glifo `gid` na ordem-padrao, ou `None` se nao ha."""
    return GLIFOS_MAC[gid] if 0 <= gid < len(GLIFOS_MAC) else None


# --------------------------------------------------------------------------- #
#  A fonte: codigo -> glifo
# --------------------------------------------------------------------------- #
def cmap_da_fonte(dados: bytes) -> dict[int, int]:
    """`{codigo: id do glifo}` lido da tabela `cmap` de um TrueType.

    Le a subtabela (1,0) formato 0 — Mac, 256 codigos, um byte cada — e, sem
    ela, a (3,0) formato 4 — Windows simbolica, codigos em 0xF000+. Sao as duas
    que o Ghostscript grava nesses subconjuntos (as duas, com o mesmo
    conteudo, nos PDFs medidos). Fonte malformada devolve `{}`: e a resposta
    honesta, e o texto fica cru em vez de virar outra coisa.
    """
    try:
        return _cmap(dados)
    except (struct.error, IndexError, ValueError) as erro:
        log.debug("cmap ilegivel: %s", erro)
        return {}


def _cmap(b: bytes) -> dict[int, int]:
    n = struct.unpack(">H", b[4:6])[0]
    tabelas: dict[str, int] = {}
    for i in range(n):
        tag, _soma, inicio, _tam = struct.unpack(">4sIII", b[12 + 16 * i : 28 + 16 * i])
        tabelas[tag.decode("latin-1")] = inicio
    if "cmap" not in tabelas:
        return {}
    base = tabelas["cmap"]
    subtabelas = {}
    for i in range(struct.unpack(">H", b[base + 2 : base + 4])[0]):
        plat, cod, desloc = struct.unpack(">HHI", b[base + 4 + 8 * i : base + 12 + 8 * i])
        subtabelas[(plat, cod)] = base + desloc

    s = subtabelas.get((1, 0))
    if s is not None and struct.unpack(">H", b[s : s + 2])[0] == 0:
        return {c: b[s + 6 + c] for c in range(256) if b[s + 6 + c]}

    s = subtabelas.get((3, 0))
    if s is not None and struct.unpack(">H", b[s : s + 2])[0] == 4:
        saida = {}
        for cod, gid in _formato4(b, s).items():
            if _BASE_SIMBOLICA <= cod <= _BASE_SIMBOLICA + 0xFF:
                saida[cod - _BASE_SIMBOLICA] = gid
        return saida
    return {}


def _formato4(b: bytes, s: int) -> dict[int, int]:
    dobro = struct.unpack(">H", b[s + 6 : s + 8])[0]
    seg = dobro // 2
    fins = struct.unpack(f">{seg}H", b[s + 14 : s + 14 + dobro])
    inicios = struct.unpack(f">{seg}H", b[s + 16 + dobro : s + 16 + 2 * dobro])
    deltas = struct.unpack(f">{seg}h", b[s + 16 + 2 * dobro : s + 16 + 3 * dobro])
    pos_ro = s + 16 + 3 * dobro
    ros = struct.unpack(f">{seg}H", b[pos_ro : pos_ro + dobro])
    saida = {}
    for k in range(seg):
        for cod in range(inicios[k], min(fins[k], 0xFFFE) + 1):
            if ros[k] == 0:
                gid = (cod + deltas[k]) & 0xFFFF
            else:
                a = pos_ro + 2 * k + ros[k] + 2 * (cod - inicios[k])
                gid = struct.unpack(">H", b[a : a + 2])[0]
                if gid:
                    gid = (gid + deltas[k]) & 0xFFFF
            if gid:
                saida[cod] = gid
    return saida


def tabela_de_letras(cmap: dict[int, int]) -> dict[str, str]:
    """`{caractere cru que o MuPDF entrega: texto de verdade}`.

    O MuPDF, sem tabela de letras, entrega o proprio codigo como caractere
    (`chr(2)` pro codigo 2). Codigo cujo glifo nao tem texto fica de fora — e
    o caractere cru passa adiante, contado como embaralhado.
    """
    saida = {}
    for cod, gid in cmap.items():
        letra = letra_do_glifo(gid)
        if letra is not None:
            saida[chr(cod)] = letra
    return saida


# --------------------------------------------------------------------------- #
#  A decodificacao (pura)
# --------------------------------------------------------------------------- #
def _chave(origem) -> tuple[float, float]:  # noqa: ANN001 - tupla do MuPDF
    return (round(float(origem[0]), _CASAS), round(float(origem[1]), _CASAS))


def posicoes_desenhadas(raw_sem_espacos: dict, fontes: set[str]) -> set[tuple[float, float]]:
    """As posicoes dos caracteres das `fontes` na extracao SEM espaco inventado."""
    return {
        _chave(c.get("origin", (0.0, 0.0)))
        for bloco in raw_sem_espacos.get("blocks", ())
        if bloco.get("type", _BLOCO_DE_TEXTO) == _BLOCO_DE_TEXTO
        for linha in bloco.get("lines", ())
        for span in linha.get("spans", ())
        if span.get("font") in fontes
        for c in span.get("chars", ())
    }


def plausivel(texto: str) -> bool:
    """O texto decodificado tem cara de idioma? Ver `VOGAIS_MIN`."""
    letras = [c for c in texto if c.isalpha()]
    if len(letras) < LETRAS_PARA_JULGAR:
        return True
    razao = sum(c in VOGAIS for c in letras) / len(letras)
    return VOGAIS_MIN <= razao <= VOGAIS_MAX


def decodificar(
    raw: dict,
    tabelas: dict[str, dict[str, str]],
    desenhados: set[tuple[float, float]],
) -> tuple[dict, int]:
    """`rawdict` -> `dict` (spans com `text`), traduzindo as fontes quebradas.

    Funcao pura: entra o que o MuPDF devolveu, sai a mesma estrutura no formato
    que o `pdf_reader.linhas_da_pagina` ja entende, e quantos caracteres foram
    traduzidos (vira diagnostico).

    Se o resultado nao for `plausivel`, devolve o texto CRU — com os codigos de
    controle —, e e o classificador quem diz que o livro e ilegivel. Trocar
    quadrados por sopa de letras esconderia o defeito em vez de corrigi-lo.
    """
    trocados = 0
    traduzido: list[str] = []
    blocos = []
    for bloco in raw.get("blocks", ()):
        if bloco.get("type", _BLOCO_DE_TEXTO) != _BLOCO_DE_TEXTO:
            blocos.append(bloco)
            continue
        linhas = []
        for linha in bloco.get("lines", ()):
            spans = []
            for span in linha.get("spans", ()):
                chars = span.get("chars", ())
                cru = "".join(c.get("c", "") for c in chars)
                tabela = tabelas.get(span.get("font", ""))
                if tabela is None:
                    texto = cru
                else:
                    partes = []
                    for c in chars:
                        ch = c.get("c", "")
                        if ch == " " and _chave(c.get("origin", (0.0, 0.0))) not in desenhados:
                            # O espaco que o MuPDF inventou no vao da linha
                            # justificada: nao e codigo da fonte, e espaco mesmo.
                            partes.append(ch)
                            continue
                        letra = tabela.get(ch)
                        if letra is None:
                            # Codigo sem glifo de texto (.notdef, enfeite). Se e
                            # codigo de controle, e quadrado na tela e silencio
                            # na voz: sai. O resto passa cru, e quem conta e o
                            # classificador.
                            if ord(ch[:1] or " ") >= _PRIMEIRO_CODIGO_IMPRIMIVEL:
                                partes.append(ch)
                            continue
                        partes.append(letra)
                        trocados += 1
                    texto = "".join(partes)
                    traduzido.append(texto)
                novo = {k: v for k, v in span.items() if k != "chars"}
                novo["text"] = texto
                novo["_cru"] = cru
                spans.append(novo)
            linhas.append({**linha, "spans": spans})
        blocos.append({**bloco, "lines": linhas})

    recusar = bool(trocados) and not plausivel(" ".join(traduzido))
    if recusar:
        log.debug("traducao por glifo recusada: o resultado nao tem cara de idioma")
        trocados = 0
    for bloco in blocos:
        for linha in bloco.get("lines", ()):
            for span in linha.get("spans", ()):
                cru = span.pop("_cru", None)
                if recusar and cru is not None:
                    span["text"] = cru
    return {**raw, "blocks": blocos}, trocados


# --------------------------------------------------------------------------- #
#  O lado sujo: um por documento, porque a tabela de cada fonte e cara de ler
# --------------------------------------------------------------------------- #
def _renumerada(doc, xref: int) -> bool:  # noqa: ANN001 - fitz.Document
    """A fonte tem a assinatura do defeito? Ver "Qual fonte conta" no topo."""
    if doc.xref_get_key(xref, "ToUnicode")[0] != "null":
        return False
    if doc.xref_get_key(xref, "Encoding")[0] != "null":
        return False
    tipo, valor = doc.xref_get_key(xref, "FirstChar")
    try:
        return tipo == "int" and int(valor) < _PRIMEIRO_CODIGO_IMPRIMIVEL
    except ValueError:
        return False


class Decodificador:
    """Traduz as paginas de UM documento aberto. Guarda a tabela de cada fonte.

    Por documento e nao global porque a chave e o `xref`, que so vale dentro do
    arquivo; e porque ler a fonte embutida a cada pagina custaria 788 extracoes
    da mesma fonte na Divina Comedia.
    """

    def __init__(self, doc) -> None:  # noqa: ANN001 - fitz.Document
        self._doc = doc
        self._por_xref: dict[int, dict[str, str] | None] = {}

    def _tabela(self, xref: int) -> dict[str, str] | None:
        if xref not in self._por_xref:
            tabela: dict[str, str] | None = None
            if _renumerada(self._doc, xref):
                try:
                    dados = self._doc.extract_font(xref)[3]
                except Exception as erro:  # noqa: BLE001 - fonte ruim nao para a pagina
                    log.debug("fonte %d ilegivel: %s", xref, erro)
                    dados = b""
                tabela = tabela_de_letras(cmap_da_fonte(dados)) if dados else None
            self._por_xref[xref] = tabela or None
        return self._por_xref[xref]

    def fontes_quebradas(self, pagina) -> dict[str, dict[str, str]]:  # noqa: ANN001 - fitz.Page
        """`{nome como o span mostra: tabela}` das fontes sem tabela de letras.

        So TrueType: o Helvetica dos numeros de pagina destes mesmos PDFs e
        Type1 sem `/ToUnicode` tambem, e sai certo — Type1 padrao tem
        codificacao implicita. Incluir Type1 estragou justamente os numeros
        que estavam bons.

        Dois subconjuntos com o mesmo nome e tabelas diferentes na mesma pagina
        ficam de fora: o span nao diz de qual xref veio, e chutar seria trocar
        quadrado por letra errada.
        """
        saida: dict[str, dict[str, str]] = {}
        ambiguos: set[str] = set()
        for xref, _ext, tipo, base, *_ in pagina.get_fonts():
            if tipo != _TIPO_TRUETYPE:
                continue
            tabela = self._tabela(xref)
            if tabela is None:
                continue
            nome = base.split("+", 1)[-1]  # o span mostra sem o "DAMLFY+"
            if nome in saida and saida[nome] != tabela:
                ambiguos.add(nome)
            saida[nome] = tabela
        for nome in ambiguos:
            del saida[nome]
        return saida

    def dict_da_pagina(self, pagina) -> tuple[dict, int]:  # noqa: ANN001 - fitz.Page
        """O `get_text("dict")` da pagina, com as letras recuperadas se precisar.

        Pagina sem fonte quebrada devolve o `get_text("dict")` de sempre,
        intocado — ver "A regra que protege o resto do acervo" no topo.
        """
        import fitz

        tabelas = self.fontes_quebradas(pagina)
        if not tabelas:
            return pagina.get_text("dict"), 0
        sem_espacos = pagina.get_text(
            "rawdict", flags=fitz.TEXTFLAGS_RAWDICT | fitz.TEXT_INHIBIT_SPACES
        )
        desenhados = posicoes_desenhadas(sem_espacos, set(tabelas))
        return decodificar(pagina.get_text("rawdict"), tabelas, desenhados)

    def texto_da_pagina(self, pagina) -> str:  # noqa: ANN001 - fitz.Page
        """O `get_text()` da pagina, com as letras recuperadas. Pro classificador.

        Mesmo atalho de `dict_da_pagina`: sem fonte quebrada, e o `get_text()`
        de sempre, e a classificacao dos livros bons nao muda.
        """
        if not self.fontes_quebradas(pagina):
            return pagina.get_text()
        dados, _ = self.dict_da_pagina(pagina)
        return texto_do_dict(dados)


def texto_do_dict(dados: dict) -> str:
    """Linhas de um `dict` do MuPDF juntadas com `\\n`, como o `get_text()`."""
    return "\n".join(
        "".join(s.get("text", "") for s in linha.get("spans", ()))
        for bloco in dados.get("blocks", ())
        if bloco.get("type", _BLOCO_DE_TEXTO) == _BLOCO_DE_TEXTO
        for linha in bloco.get("lines", ())
    )


def contar_embaralhados(texto: str) -> int:
    """Quantos caracteres sao codigo cru (controle ou U+FFFD) — os quadrados."""
    return sum(
        1
        for c in texto
        if c == "�" or (ord(c) < 32 and c not in "\n\r\t") or 0x7F <= ord(c) < 0xA0
    )
