"""De `list[Linha]` crua pra `list[Block]` falavel. O ponto mais critico do M3.

Um PDF lido cru e insuportavel de ouvir. Ele fala "Doze Horas de Terror 47" no
meio de uma frase (cabecalho e numero de pagina), le `co-` / `racao` como duas
palavras, e trata cada quebra de linha como fim de frase — o que faz a narracao
soar como uma lista de compras. Nada disso e visivel lendo com os olhos, que
pulam por cima; so aparece no ouvido.

## Por que isto e logica pura

Todas as heuristicas daqui operam sobre `Linha` (texto + geometria), nunca sobre
`fitz.Page`. E o que permite testar "linha terminada em hifen junta com a
proxima" com tres linhas escritas a mao, em vez de um PDF de fixture. Ver
`base.Linha`.

## A ordem das heuristicas nao e arbitraria

1. **Unicode primeiro**, porque as regras seguintes casam com `-`, `.` e aspas —
   e um PDF traz `‐`, `­`, `…` e aspas curvas que nao casariam.
2. **Colunas antes de tudo que olha vizinhanca**, porque em duas colunas a
   "proxima linha" na ordem crua e a de outra coluna: de-hifenizar ou refluir
   antes de reordenar junta paragrafos que nao tem nada a ver um com o outro.
3. **Cabecalho/rodape e numero de pagina antes do refluxo**, senao o refluxo
   costura o titulo corrido do cabecalho dentro do paragrafo.
4. **De-hifenizacao antes do refluxo**, porque a de-hifenizacao junta duas
   linhas e o refluxo precisa ver o resultado.

## Uma decisao que vale registrar

`caption` **nao apaga nada.** Bloco com muito nao-alfabetico (formula, tabela)
ou com menos de 3 palavras vira `kind="caption"`, que a config
`leitor.pular_legendas` decide pular na hora de narrar. O texto continua no
`Document` e continua visivel na tela. Apagar seria mais simples e seria pior:
o erro ficaria invisivel, e uma heuristica com falso positivo invisivel e uma
heuristica que ninguem conserta.
"""

from __future__ import annotations

import logging
import re
import statistics
import unicodedata
from collections import Counter
from collections.abc import Sequence

from aidiobook.ingest.base import Block, Linha, TipoBloco

log = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
#  Limiares — nivel de modulo pra que teste cite a constante, nao o numero
# --------------------------------------------------------------------------- #
# Lacuna horizontal, em fracao da largura da pagina, que separa duas colunas.
GAP_COLUNA = 0.08
# So vale a pena falar em coluna se os dois lados tiverem corpo de verdade.
MIN_LINHAS_COLUNA = 4

# Cabecalho/rodape: quantas linhas de cada ponta da pagina sao candidatas, e em
# que fracao das paginas o mesmo texto tem que aparecer pra ser considerado
# repeticao de layout (e nao coincidencia).
LINHAS_DE_BORDA = 2
FRACAO_RECORRENTE = 0.30
# Abaixo disto a estatistica de recorrencia nao significa nada: com 3 paginas,
# qualquer linha que apareca uma vez ja da 33%.
MIN_PAGINAS_RECORRENCIA = 5

# Nota de rodape / texto miudo: fracao do tamanho de fonte do corpo.
FONTE_MIUDA = 0.80
# Titulo: fonte notavelmente maior que a do corpo.
FONTE_TITULO = 1.15

# Refluxo: linha mais curta que isto (fracao da largura mediana) e fim de
# paragrafo, nao meio dele.
LARGURA_CURTA = 0.75
# Recuo de primeira linha, em fracao da largura mediana da linha.
INDENTE_MIN = 0.02
# Espaco vertical entre linhas que denuncia troca de paragrafo. So vale como
# ULTIMO recurso, quando o documento nao tem entrelinha reconhecivel — ver
# `_folga_tipica` e `GAP_ACIMA_DA_ENTRELINHA`, que e o caminho normal.
GAP_VERTICAL = 0.55

# Quanto a folga precisa passar da entrelinha DO DOCUMENTO pra virar paragrafo,
# em fracao da altura da linha. Meia linha: pular linha de verdade abre uma
# altura inteira, e metade disso ja separa com folga de qualquer entrelinha.
GAP_ACIMA_DA_ENTRELINHA = 0.5
# Abaixo disto nao da pra dizer qual e a entrelinha do documento (capa, indice,
# pagina solta) e o fallback antigo vale mais que um palpite.
MIN_AMOSTRAS_FOLGA = 20
# E a folga mais comum tem que ser comum MESMO. Num PDF diagramado em caixas
# soltas nao existe entrelinha unica, e inventar uma seria pior que nao ter.
FRACAO_FOLGA_DOMINANTE = 0.25

# Bloco com mais nao-alfabeticos que isto e formula/tabela, nao prosa.
RAZAO_NAO_PROSA = 0.40
MIN_PALAVRAS_PROSA = 3

# Quantas "palavras" de uma letra SEGUIDAS marcam tipografia espacada (capa,
# colofao) em vez de prosa — o `A S A G A D O S C A P E L I N O S` da capa dos
# Capelinos, que o TTS lia letra por letra.
#
# A primeira versao disto contava a FRACAO de letras soltas no bloco, e estava
# errada: "a casa e o campo e o rio e o mar e a serra" da 0,64 e viraria
# legenda. O sinal certo e a corrida — letter-spacing produz letras
# CONSECUTIVAS, e o portugues nao. Medido em 4.338 blocos de 4 livros reais:
#
#     maior corrida  0 :  480 blocos        corrida  4 :   1   <- "c o m a espera"
#     maior corrida  1 : 3224               corrida  5 :   1
#     maior corrida  2 :  629  <- teto da prosa
#     maior corrida  3 :    0  <- o vao                corrida  7 :   3  "H E R E S I S"
#                                                      corrida 17 :   3  capa
#                                                      corrida 20 :   1  capa
#
# 6 fica no vao entre a prosa (ate 5) e o colofao (7). Nao 3, que e o vao
# aparente: os blocos de corrida 4 e 5 sao PROSA de verdade com uma palavra
# espacada no meio ("ja incomodada c o m a espera"), e calar o paragrafo inteiro
# por causa de uma palavra seria pior do que ler a palavra errada.
CORRIDA_LETRA_SOLTA = 6

# --------------------------------------------------------------------------- #
#  Unicode
# --------------------------------------------------------------------------- #
# NFKC ja resolve as ligaduras tipograficas (fi fl ff ffi ffl) e boa parte das
# larguras estranhas. O que sobra e o que NFKC deixa passar de proposito.
#
# Escrito como escape \uXXXX de proposito: metade destes caracteres e INVISIVEL
# no editor (soft hyphen, zero-width space, BOM). Colados literais, ninguem
# consegue revisar esta tabela nem perceber se um sumir num copy/paste.
_TRADUCAO = {
    "\u00ad": "",  # soft hyphen: invisivel na tela, virava "co- racao" na fala
    "\u200b": "",  # zero-width space
    "\ufeff": "",  # BOM perdido no meio do texto
    "\u2018": "'",
    "\u2019": "'",
    "\u201a": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u201e": '"',
    "\u2032": "'",
    "\u2033": '"',
    "\u00a0": " ",  # nbsp
    "\u2009": " ",  # thin space
    "\u202f": " ",  # narrow nbsp
    "\t": " ",
    # O travessao (\u2014) NAO entra aqui. Em portugues ele ABRE FALA
    # ("\u2014 Bom dia"), e tanto o refluxo quanto o segmenter dependem disso
    # pra reconhecer dialogo. Trocar por hifen apagaria o sinal.
}
_TABELA = str.maketrans(_TRADUCAO)

_ESPACOS = re.compile(r" {2,}")

# Numero de pagina isolado: "47", "- 47 -", "xiv", "— 128 —".
_NUMERO_DE_PAGINA = re.compile(
    r"^\s*[-–—\[(]?\s*(\d{1,4}|[ivxlcdm]{1,7}|[IVXLCDM]{1,7})\s*[-–—\])]?\s*$"
)

# Marca de nota de rodape colada numa palavra: "...disse ele[12] e saiu".
# `\w` em Python 3 ja e Unicode, entao pega "acao[3]" sem listar acentuada.
_MARCA_DE_NOTA = re.compile(r"(?<=\w)\[\d{1,3}\]")

# Cabecalho de capitulo. Tres idiomas de convencao: PT, EN e o algarismo solto.
_TITULO_CAPITULO = re.compile(
    r"^\s*(cap[ií]tulo|chapter|parte|part|livro|book|se[cç][aã]o|section|"
    r"ato|act|prefácio|prefacio|preface|prólogo|prologo|prologue|ep[ií]logo|"
    r"epilogue|introdu[cç][aã]o|introduction|ap[eê]ndice|appendix)\b"
    r"\s*[\dIVXLCDMivxlcdm]*\s*[.:—–-]?\s*",
    re.IGNORECASE,
)

# Fim de frase, para o refluxo. Inclui aspas e parenteses de fechamento, porque
# `disse ele."` termina frase tanto quanto `disse ele.`
_FIM_DE_FRASE = re.compile(r'[.!?…]["\'»)\]]*\s*$')

# Abertura de fala: em prosa PT-BR, travessao no comeco da linha e sempre
# paragrafo novo, nao continuacao.
_ABRE_FALA = re.compile(r"^\s*[—–-]\s*\S")


def normalizar_unicode(texto: str) -> str:
    """NFKC + ligaduras + aspas retas + soft-hyphen fora.

    Roda ANTES de qualquer regex deste modulo. As heuristicas abaixo casam com
    `-`, `.` e `"`, e um PDF real traz `‐`, `…` e `”` — sem esta passagem elas
    simplesmente nao disparam, e o defeito fica silencioso.
    """
    t = unicodedata.normalize("NFKC", texto or "")
    t = t.translate(_TABELA)
    return _ESPACOS.sub(" ", t)


# --------------------------------------------------------------------------- #
#  0. Fragmentos da mesma linha visual
# --------------------------------------------------------------------------- #
# Fracao da altura da linha que duas linhas precisam compartilhar em Y pra serem
# consideradas a MESMA linha visual.
SOBREPOSICAO_LINHA = 0.5


def juntar_fragmentos(linhas: Sequence[Linha], largura_pagina: float) -> list[Linha]:
    """Junta os pedacos de uma mesma linha visual numa `Linha` so.

    ## Por que isto existe (medido, nao suposto)

    Em texto JUSTIFICADO com espaco largo entre palavras, o PyMuPDF as vezes
    devolve **uma "linha" por palavra**. Medido numa pagina real dos Capelinos:

        y[472.1..486.3] x[ 28.3.. 94.1]  'magnificas '
        y[472.1..486.3] x[111.0..161.5]  'ocasioes '
        y[472.1..486.3] x[178.4..196.3]  'do '
        y[472.1..486.3] x[213.2..298.4]  'renascimento. '

    Sem juntar, cada palavra vira uma linha curta e recuada — ou seja, dispara
    TODAS as regras de fim de paragrafo do refluxo de uma vez. O resultado no
    livro inteiro: 336 blocos de uma palavra so, 27 deles de uma letra so, e
    351 "frases" com menos de 12 caracteres. Em audio isso e a narracao parando
    a cada palavra.

    ## A guarda que impede estragar duas colunas

    Duas colunas tambem tem pedacos na mesma faixa de Y, e junta-los costuraria
    a linha da esquerda com a da direita. O que separa os dois casos e a
    LACUNA: vao entre palavras e de ~4% da largura da pagina, vao entre colunas
    passa de `GAP_COLUNA` (8%) — que e o mesmo numero que o detector de coluna
    ja usa, de proposito.
    """
    if not linhas:
        return []

    saida: list[Linha] = []
    for banda in _bandas(linhas):
        saida.extend(_juntar_banda(banda, largura_pagina))
    saida.sort(key=lambda ln: (ln.y0, ln.x0))
    return _grudar_capitulares(saida)


def _bandas(linhas: Sequence[Linha]) -> list[list[Linha]]:
    """Agrupa por faixa vertical: linhas que se sobrepoem em Y.

    A sobreposicao e medida contra a MAIOR das duas alturas, e nao a menor. Com
    a menor, uma capitular alta (o "Y" de "Yacob" ocupando 3 linhas de altura)
    sobrepoe 100% de cada uma das tres linhas ao lado dela e costura as tres
    numa banda so — o paragrafo sai embaralhado, que foi o que apareceu nos
    Capelinos: "Ygrande, forte, ... em se" seguido de "acob ben Matan".
    """
    bandas: list[list[Linha]] = []
    for ln in sorted(linhas, key=lambda x: (x.y0, x.x0)):
        for banda in reversed(bandas):
            ref = banda[0]
            sobreposicao = min(ln.y1, ref.y1) - max(ln.y0, ref.y0)
            maior = max(ln.y1 - ln.y0, ref.y1 - ref.y0, 1e-6)
            if sobreposicao / maior >= SOBREPOSICAO_LINHA:
                banda.append(ln)
                break
        else:
            bandas.append([ln])
    return bandas


def _grudar_capitulares(linhas: Sequence[Linha]) -> list[Linha]:
    """Cola a capitular de varias linhas de altura na palavra que ela comeca.

    Depois de `_bandas`, a capitular alta fica sozinha na propria "linha" — e
    sem esta passagem o "Y" viraria um bloco separado e o livro comecaria o
    capitulo dizendo "i" e depois "acob ben Matan".

    A geometria herdada e **toda** a da linha de TEXTO, inclusive o `x0` — e o
    `x0` foi o detalhe que custou uma segunda rodada. Herdando a margem da
    capitular, a primeira linha do paragrafo fica na margem e a segunda no
    recuo da capitular: exatamente a transicao "margem -> recuo" que o refluxo
    le como paragrafo novo. O resultado era o capitulo abrindo com
    "Yacob ben Matan, fariseu e rigoroso seguidor da lei" como um paragrafo, e
    "judaica, abastado membro do Sanhedrin..." como outro.

    O tamanho de fonte tambem vem da linha de texto, senao o paragrafo inteiro
    seria confundido com titulo.
    """
    saida: list[Linha] = []
    pular = False
    for i, ln in enumerate(linhas):
        if pular:
            pular = False
            continue
        proxima = linhas[i + 1] if i + 1 < len(linhas) else None
        if saida and _capitular_da_anterior(ln, saida[-1]):
            # A capitular pertence a linha JA emitida (ver `_capitular_da_anterior`).
            anterior = saida[-1]
            saida[-1] = Linha(
                texto=ln.texto.strip() + anterior.texto.lstrip(),
                pagina=anterior.pagina,
                x0=anterior.x0,
                y0=anterior.y0,
                x1=anterior.x1,
                y1=anterior.y1,
                tamanho=anterior.tamanho,
                negrito=anterior.negrito,
            )
            continue
        if proxima is not None and _e_capitular(ln, proxima):
            saida.append(
                Linha(
                    texto=ln.texto.strip() + proxima.texto.lstrip(),
                    pagina=proxima.pagina,
                    x0=proxima.x0,
                    y0=proxima.y0,
                    x1=proxima.x1,
                    y1=proxima.y1,
                    tamanho=proxima.tamanho,
                    negrito=proxima.negrito,
                )
            )
            pular = True
            continue
        saida.append(ln)
    return saida


def _capitular_da_anterior(ln: Linha, anterior: Linha) -> bool:
    """A capitular decora a linha ANTERIOR, nao a proxima?

    Existem as duas geometrias no acervo dele, e a diferenca esta em onde a
    caixa da capitular COMECA. Medido nos dois livros:

    - `6-Jesus…` p.31, o "Y" de "Yacob": cap `y 361,05..431,44`; a linha dele
      ("acob ben Matan…") comeca em `365,72`. A capitular abre **junto** com o
      texto, entao a linha certa e a PROXIMA — e e o que `_e_capitular` faz.
    - `1-A Queda dos Anjos` p.1, o "O" de "Os sumerios": cap `y 567,41..644,25`;
      a linha dele ("s sumerios eram uma raca…") vai de `551,33` a `567,64`. A
      caixa da capitular comeca **no fim** dessa linha e desce cobrindo as tres
      seguintes. Olhando so pra frente, o "O" grudava na linha 2 e o Prologo
      abria com *"s sumerios … que se tinha Oimplantado no vale"* — foi o que
      ele viu na tela e ouviu no audio.

    Os dois testes que separam os casos, e nenhum sozinho basta:

    1. **O topo da capitular cai dentro da linha anterior** (`y0` entre o `y0` e
       o `y1` dela). No caso do "Y", a linha anterior e o titulo "Capitulo 1",
       que termina 21 pt acima da capitular — nao cai dentro, e o caminho antigo
       continua valendo.
    2. **A linha anterior esta recuada a DIREITA da capitular** (`x0` estritamente
       maior). E o texto escorrendo ao lado dela. Sem o "estritamente", a ultima
       linha de um paragrafo comum — que comeca na mesma margem — seria candidata
       a receber a capitular do paragrafo SEGUINTE.
    """
    letra = ln.texto.strip()
    return (
        len(letra) == 1
        and letra.isalpha()
        and ln.pagina == anterior.pagina
        and anterior.tamanho > 0
        and ln.tamanho >= FONTE_TITULO * anterior.tamanho
        and anterior.x0 > ln.x0
        and anterior.y0 <= ln.y0 <= anterior.y1
        # A capitular desce ALEM da linha que decora — e o que a torna capitular
        # de varias linhas, e nao uma letra solta na mesma faixa.
        and ln.y1 > anterior.y1
    )


def _e_capitular(ln: Linha, proxima: Linha) -> bool:
    letra = ln.texto.strip()
    return (
        len(letra) == 1
        and letra.isalpha()
        and ln.pagina == proxima.pagina
        and proxima.tamanho > 0
        and ln.tamanho >= FONTE_TITULO * proxima.tamanho
        # A capitular fica a ESQUERDA do texto e comeca na mesma altura dele.
        and proxima.x0 >= ln.x0
        and abs(proxima.y0 - ln.y0) <= max(proxima.y1 - proxima.y0, 1.0)
    )


def _juntar_banda(banda: Sequence[Linha], largura_pagina: float) -> list[Linha]:
    if len(banda) == 1:
        return list(banda)

    limite = GAP_COLUNA * largura_pagina if largura_pagina > 0 else float("inf")
    grupos: list[list[Linha]] = [[]]
    anterior: Linha | None = None
    for ln in sorted(banda, key=lambda x: x.x0):
        if anterior is not None and (ln.x0 - anterior.x1) > limite:
            grupos.append([])
        grupos[-1].append(ln)
        anterior = ln
    return [_fundir(g) for g in grupos if g]


def _fundir(pedacos: Sequence[Linha]) -> Linha:
    if len(pedacos) == 1:
        return pedacos[0]

    texto = pedacos[0].texto
    for atual, seguinte in zip(pedacos, pedacos[1:], strict=False):
        texto = texto + ("" if _cola_sem_espaco(atual, seguinte) else " ") + seguinte.texto
    # Tamanho do pedaco mais LONGO, nao a media: uma capitular de 40pt no
    # comeco da linha inflaria a media e a linha viraria "titulo".
    dominante = max(pedacos, key=lambda p: len(p.texto))
    return Linha(
        texto=texto,
        pagina=pedacos[0].pagina,
        x0=min(p.x0 for p in pedacos),
        y0=min(p.y0 for p in pedacos),
        x1=max(p.x1 for p in pedacos),
        y1=max(p.y1 for p in pedacos),
        tamanho=dominante.tamanho,
        negrito=any(p.negrito for p in pedacos),
    )


def _cola_sem_espaco(atual: Linha, seguinte: Linha) -> bool:
    """A capitular gruda na palavra: "A" + "INDA" e "AINDA", nao "A INDA".

    Sem isto o TTS le duas palavras onde ha uma — defeito visto no Vaga-Lume
    ("A INDA ontem passei por la"). A assinatura da capitular e ser uma letra
    so numa fonte bem maior que a do resto da linha.
    """
    if atual.texto.endswith((" ", "-", "‐")):
        return True
    letra = atual.texto.strip()
    return (
        len(letra) == 1
        and letra.isalpha()
        and seguinte.tamanho > 0
        and atual.tamanho >= FONTE_TITULO * seguinte.tamanho
    )


# --------------------------------------------------------------------------- #
#  1. Colunas
# --------------------------------------------------------------------------- #
def ordenar_colunas(linhas: Sequence[Linha], largura_pagina: float) -> list[Linha]:
    """Reordena as linhas de UMA pagina respeitando duas colunas, se houver.

    O `get_text` do PyMuPDF ja devolve em ordem de leitura na maioria dos casos,
    mas em duas colunas ele as vezes intercala — e ai o texto sai alternando
    entre a coluna esquerda e a direita a cada linha, que e o pior resultado
    possivel: some no meio da frase e volta noutro assunto.

    Detecta pela lacuna horizontal: se existe uma faixa vertical vazia com mais
    de `GAP_COLUNA` da largura, e os dois lados tem corpo, e coluna.
    """
    if len(linhas) < MIN_LINHAS_COLUNA * 2 or largura_pagina <= 0:
        return list(linhas)

    corte = _achar_corte_de_coluna(linhas, largura_pagina)
    if corte is None:
        return list(linhas)

    esquerda = [ln for ln in linhas if ln.x0 < corte]
    direita = [ln for ln in linhas if ln.x0 >= corte]
    if len(esquerda) < MIN_LINHAS_COLUNA or len(direita) < MIN_LINHAS_COLUNA:
        return list(linhas)

    return sorted(esquerda, key=lambda ln: ln.y0) + sorted(direita, key=lambda ln: ln.y0)


def _achar_corte_de_coluna(linhas: Sequence[Linha], largura_pagina: float) -> float | None:
    """x do inicio da segunda coluna, ou None se a pagina e de coluna unica.

    Procura a maior lacuna entre o fim de uma linha (`x1`) e o inicio da
    seguinte (`x0`) na ordem horizontal. Uma pagina de coluna unica nao tem
    lacuna nenhuma: as linhas se sobrepoem horizontalmente quase todas.
    """
    # Uma coluna existe se ha um x onde NENHUMA linha cruza. Varremos os
    # candidatos (os x0 distintos) e medimos o vao livre a esquerda deles.
    candidatos = sorted({round(ln.x0, 1) for ln in linhas if not ln.vazia})
    minimo = GAP_COLUNA * largura_pagina
    melhor: float | None = None
    melhor_vao = minimo

    for x in candidatos:
        # Linhas que ficam inteiramente a esquerda de x.
        antes = [ln.x1 for ln in linhas if not ln.vazia and ln.x1 <= x]
        if len(antes) < MIN_LINHAS_COLUNA:
            continue
        # Ninguem pode cruzar o corte: linha que comeca antes e termina depois
        # e uma linha de largura cheia (titulo, tabela) e mata a hipotese.
        if any(ln.x0 < x < ln.x1 for ln in linhas if not ln.vazia):
            continue
        vao = x - max(antes)
        if vao > melhor_vao:
            melhor_vao = vao
            melhor = x
    return melhor


# --------------------------------------------------------------------------- #
#  2/3. Cabecalho, rodape e numero de pagina
# --------------------------------------------------------------------------- #
def _assinatura(texto: str) -> str:
    """Texto com digitos virando `#`, pra comparar entre paginas.

    "Doze Horas de Terror 47" e "Doze Horas de Terror 48" sao o MESMO cabecalho.
    Sem trocar os digitos, cada pagina teria uma variante unica e a contagem de
    recorrencia daria 1 em todas — a heuristica nao pegaria nada.
    """
    return re.sub(r"\d+", "#", texto.strip().casefold())


def indices_de_borda(linhas: Sequence[Linha]) -> set[int]:
    """Indices das linhas que ficam na BORDA da sua pagina (topo ou pe).

    A zona de borda encolhe em pagina pobre de linhas: `len(lns) // 4`, no
    maximo `LINHAS_DE_BORDA`. Sem isso, uma pagina com 4 linhas teria as 4
    "na borda" — e ai o miolo dela, que e o texto, seria julgado pelas mesmas
    regras do cabecalho. Nao da pra separar borda de corpo numa pagina que
    quase nao tem corpo, entao a resposta certa e olhar menos, nao mais.
    """
    por_pagina: dict[int, list[int]] = {}
    for i, ln in enumerate(linhas):
        if not ln.vazia:
            por_pagina.setdefault(ln.pagina, []).append(i)

    bordas: set[int] = set()
    for indices in por_pagina.values():
        quantas = min(LINHAS_DE_BORDA, max(1, len(indices) // 4))
        bordas.update(indices[:quantas])
        bordas.update(indices[-quantas:])
    return bordas


def achar_recorrentes(linhas: Sequence[Linha]) -> set[str]:
    """Assinaturas que aparecem na borda de mais de `FRACAO_RECORRENTE` das paginas.

    So olha a borda de cada pagina (ver `indices_de_borda`). Isso e o que protege
    o miolo: uma frase repetida no corpo (refrao, epigrafe) nao e cabecalho, e
    apagar refrao de romance seria pior que deixar o cabecalho passar.
    """
    linhas = list(linhas)
    paginas = {ln.pagina for ln in linhas if not ln.vazia}
    if len(paginas) < MIN_PAGINAS_RECORRENCIA:
        return set()

    bordas = indices_de_borda(linhas)
    por_pagina: dict[int, set[str]] = {}
    for i in bordas:
        # `set` por pagina: a mesma assinatura duas vezes na mesma pagina conta
        # uma so, senao uma pagina de tabela inflaria a estatistica sozinha.
        por_pagina.setdefault(linhas[i].pagina, set()).add(_assinatura(linhas[i].texto))

    contagem: Counter[str] = Counter()
    for assinaturas in por_pagina.values():
        contagem.update(assinaturas)

    minimo = max(2, int(FRACAO_RECORRENTE * len(paginas)))
    return {a for a, n in contagem.items() if n >= minimo and a}


def e_numero_de_pagina(texto: str) -> bool:
    """A linha, sozinha, tem a CARA de um numero de pagina (arabe ou romano).

    Cuidado ao usar isto solto: em romance classico "I", "II", "XIV" sozinhos
    numa linha sao TITULO DE CAPITULO, nao numero de pagina — e livro moderno
    faz o mesmo com "4". Quem decide descartar e `_descartar_ruido`, que so
    aceita o descarte na borda da pagina e fora de fonte de titulo.
    """
    return bool(_NUMERO_DE_PAGINA.match(texto))


# --------------------------------------------------------------------------- #
#  4. De-hifenizacao
# --------------------------------------------------------------------------- #
_TERMINA_EM_HIFEN = re.compile(r"(\w{2,})([-‐])$")


def juntar_hifen(atual: str, proxima: str) -> str | None:
    """Junta "co-" + "racao" -> "coracao". `None` se nao for hifen de quebra.

    Duas guardas contra estragar palavra composta legitima:

    - a proxima linha tem que comecar em **minuscula**. "Rio-" + "Niteroi" e
      composto proprio (a ponte), nao quebra silabica.
    - a palavra antes do hifen tem que ter 2+ letras. "a-" + "gua" existe, mas
      um hifen solto depois de uma letra e quase sempre travessao mal extraido.

    Falso negativo aqui custa "co- racao" pronunciado errado uma vez; falso
    positivo custa "guarda-chuva" virando "guardachuva" para sempre. As guardas
    inclinam pro lado barato, igual a regra 1 do classificador.
    """
    m = _TERMINA_EM_HIFEN.search(atual.rstrip())
    if not m:
        return None
    resto = proxima.lstrip()
    if not resto or not resto[0].islower():
        return None
    return atual.rstrip()[: m.start(2)] + resto


# --------------------------------------------------------------------------- #
#  5. Refluxo de paragrafo
# --------------------------------------------------------------------------- #
def _folga_tipica(linhas: Sequence[Linha], altura_mediana: float) -> float | None:
    """A entrelinha DO DOCUMENTO, em pontos. `None` quando nao da pra dizer.

    Existe porque `GAP_VERTICAL * altura_da_linha` nao e uma medida de
    entrelinha — e uma medida de LETRA. Livro com entrelinha apertada e livro
    diagramado com entrelinha generosa tem a mesma altura de letra e folgas
    completamente diferentes, e o limiar fixo so servia pro primeiro.

    Medido nos PDFs dele:

    | livro                 | altura | folga normal   | limiar antigo | cortava |
    |-----------------------|--------|----------------|---------------|---------|
    | A Queda dos Anjos     | 16,31  | 4,8 (795/806)  | 8,97          |   1%    |
    | Garota Armadura       | 13,31  | 10,7 (120/266) | 7,32          |  66%    |

    O segundo e um PDF diagramado: 10,7 pt de folga e a entrelinha NORMAL dele,
    e o limiar de 7,32 quebrava paragrafo a cada linha. O resultado era cada
    linha virar um "paragrafo" — 400 ms de pausa por linha, e as palavras
    hifenizadas no fim da linha nunca se juntavam ("ardua-" + "mente" em vez de
    "arduamente"), porque a de-hifenizacao so acontece DENTRO de um grupo.

    Uso o valor mais COMUM e nao a mediana: num documento com varias caixas de
    texto a mediana mistura folga de dentro da caixa com folga entre caixas. O
    modo isola a entrelinha, que e de longe a folga mais repetida (795 de 806 no
    primeiro livro, 120 de 266 no segundo). Se ela nao for dominante mesmo, o
    documento nao tem entrelinha unica e devolvo `None`.
    """
    folgas: Counter[float] = Counter()
    for a, b in zip(linhas, linhas[1:], strict=False):
        # Mesma pagina, descendo, e **na mesma coluna**. O alinhamento a
        # esquerda e o que torna o par entrelinha de verdade: num PDF
        # diagramado em varias caixas, o pulo de uma caixa para a outra tambem
        # e "duas linhas seguidas", e misturar os dois apaga a entrelinha. Foi
        # o que aconteceu na primeira versao desta funcao — 797 linhas do
        # `Garota Armadura` e nenhuma folga dominante, resultado `None`.
        if (
            b.pagina == a.pagina
            and b.y0 >= a.y0
            and abs(b.x0 - a.x0) <= altura_mediana
        ):
            folgas[round((b.y0 - a.y1) * 2) / 2] += 1

    total = sum(folgas.values())
    if total < MIN_AMOSTRAS_FOLGA:
        return None
    valor, quantas = folgas.most_common(1)[0]
    if quantas < FRACAO_FOLGA_DOMINANTE * total:
        return None
    return valor


def _limite_de_folga(altura_mediana: float, folga_tipica: float | None) -> float:
    """A partir de quantos pontos a folga vira paragrafo."""
    if folga_tipica is None:
        return GAP_VERTICAL * altura_mediana
    return folga_tipica + GAP_ACIMA_DA_ENTRELINHA * altura_mediana


def _fim_de_paragrafo(
    atual: Linha,
    proxima: Linha | None,
    largura_mediana: float,
    x0_corpo: float,
    altura_mediana: float,
    folga_tipica: float | None = None,
) -> bool:
    """A quebra de linha depois de `atual` termina o paragrafo?

    E o item que mais muda a naturalidade da narracao, e o mais facil de errar
    nos dois sentidos: juntar demais gruda dois paragrafos numa frase so; juntar
    de menos poe uma pausa longa a cada linha e a leitura vira telegrama.

    O sinal mais confiavel e a combinacao **linha curta + pontuacao final** —
    sozinha, "termina em ponto" dispara em toda frase no meio de um paragrafo
    (prosa e cheia de pontos), e sozinha, "linha curta" dispara em texto
    alinhado a esquerda, onde toda linha e irregular.
    """
    if proxima is None:
        return True
    # Troca de pagina com a linha anterior fechada. Cortar SEMPRE na virada de
    # pagina seria errado: continuacao de paragrafo entre paginas e o caso
    # normal, e cortar ali poe uma pausa longa no meio de uma frase.
    if (
        proxima.pagina != atual.pagina
        and not atual.texto.rstrip().endswith(("-", "‐"))
        and _FIM_DE_FRASE.search(atual.texto)
    ):
        return True

    curta = largura_mediana > 0 and atual.largura < LARGURA_CURTA * largura_mediana
    if curta and _FIM_DE_FRASE.search(atual.texto):
        return True
    # Recuo de primeira linha na PROXIMA: convencao de paragrafo em livro.
    #
    # A TRANSICAO e que conta — margem -> recuo — e nao "a proxima esta
    # recuada". Duas situacoes cobradas por isso:
    #   - capitular: as 2-4 linhas que escorrem ao lado dela ficam TODAS
    #     recuadas; sem exigir a transicao, cada uma abriria um paragrafo e o
    #     primeiro paragrafo de cada capitulo sairia picado em quatro.
    #   - a linha que VOLTA pra margem depois do recuo e continuacao do mesmo
    #     paragrafo, nao comeco de outro.
    if largura_mediana > 0:
        recuo = INDENTE_MIN * largura_mediana
        if atual.x0 - x0_corpo <= recuo < proxima.x0 - x0_corpo:
            return True
    # Espaco em branco entre as duas: paragrafo separado por linha vazia. O
    # limite sai da entrelinha do proprio documento — ver `_folga_tipica`.
    if altura_mediana > 0 and (proxima.y0 - atual.y1) > _limite_de_folga(
        altura_mediana, folga_tipica
    ):
        return True
    # Travessao abrindo fala. Sem isto, um dialogo inteiro vira um paragrafo so
    # e o TTS le as falas de dois personagens sem respirar entre elas.
    return bool(_ABRE_FALA.match(proxima.texto))


# --------------------------------------------------------------------------- #
#  6. Classificacao do bloco
# --------------------------------------------------------------------------- #
def razao_nao_alfa(texto: str) -> float:
    """Fracao de nao-letras fora espaco. Espaco fora da conta (~18% de prosa)."""
    uteis = [c for c in texto if not c.isspace()]
    if not uteis:
        return 1.0
    return sum(1 for c in uteis if not c.isalpha()) / len(uteis)


def classificar_bloco(texto: str, tamanho: float, tamanho_corpo: float) -> TipoBloco:
    """`heading` / `caption` / `para` para um bloco ja montado."""
    limpo = texto.strip()
    if not limpo:
        return "caption"
    palavras = limpo.split()

    # Titulo: fonte grande OU a convencao textual ("Capitulo IV"), e curto.
    # As duas condicoes de tamanho existem porque muito PDF de acervo perde a
    # informacao de fonte no OCR e so restaria a regex, e muito livro moderno
    # usa "4" sozinho como titulo de capitulo, onde so resta a fonte.
    if len(palavras) <= 12:
        if tamanho_corpo > 0 and tamanho >= FONTE_TITULO * tamanho_corpo:
            return "heading"
        if _TITULO_CAPITULO.match(limpo):
            return "heading"

    if len(palavras) < MIN_PALAVRAS_PROSA:
        return "caption"
    if razao_nao_alfa(limpo) > RAZAO_NAO_PROSA:
        return "caption"
    # Tipografia espacada: a capa nao e narravel, e nao ha como remontar as
    # palavras dela. O texto cru do PDF e literalmente
    # `'A S A G A D O S C A P E L I N O S '` — espaco simples entre TUDO, entao
    # o limite entre palavras so existe na posicao dos caracteres e some na
    # extracao por linha. Reconhecer que o bloco nao e prosa e o que da pra
    # fazer com honestidade: ele continua na tela, e so nao e falado.
    if _corrida_de_letras_soltas(palavras) >= CORRIDA_LETRA_SOLTA:
        return "caption"
    return "para"


def _corrida_de_letras_soltas(palavras: Sequence[str]) -> int:
    """A maior sequencia de "palavras" de uma letra so, seguidas."""
    melhor = atual = 0
    for p in palavras:
        atual = atual + 1 if (len(p) == 1 and p.isalpha()) else 0
        melhor = max(melhor, atual)
    return melhor


# --------------------------------------------------------------------------- #
#  O pipeline
# --------------------------------------------------------------------------- #
def limpar(
    linhas: Sequence[Linha],
    *,
    largura_pagina: float = 0.0,
    diagnostico: dict[str, int] | None = None,
) -> list[Block]:
    """`list[Linha]` crua -> `list[Block]` falavel. E a funcao publica do modulo.

    `diagnostico` (opcional) recebe a contagem do que cada heuristica comeu. O
    `dump` da CLI imprime isso: heuristica sem contador e heuristica que ninguem
    audita, e o criterio do M3 e justamente ler a saida cacando defeito.
    """
    diag = diagnostico if diagnostico is not None else {}

    linhas = [
        Linha(
            texto=normalizar_unicode(ln.texto).strip(),
            pagina=ln.pagina,
            x0=ln.x0,
            y0=ln.y0,
            x1=ln.x1,
            y1=ln.y1,
            tamanho=ln.tamanho,
            negrito=ln.negrito,
        )
        for ln in linhas
    ]
    linhas = [ln for ln in linhas if not ln.vazia]
    if not linhas:
        return []

    linhas = _reordenar_por_pagina(linhas, largura_pagina)
    tamanho_corpo = _tamanho_do_corpo(linhas)
    linhas = _descartar_ruido(linhas, tamanho_corpo, diag)
    if not linhas:
        return []

    grupos = _agrupar_em_paragrafos(linhas)
    return _montar_blocos(grupos, tamanho_corpo, diag)


def _reordenar_por_pagina(linhas: Sequence[Linha], largura_pagina: float) -> list[Linha]:
    if largura_pagina <= 0:
        return list(linhas)
    saida: list[Linha] = []
    atual: list[Linha] = []
    pagina = linhas[0].pagina
    for ln in linhas:
        if ln.pagina != pagina:
            saida.extend(_arrumar_pagina(atual, largura_pagina))
            atual = []
            pagina = ln.pagina
        atual.append(ln)
    saida.extend(_arrumar_pagina(atual, largura_pagina))
    return saida


def _arrumar_pagina(linhas: Sequence[Linha], largura_pagina: float) -> list[Linha]:
    """Junta fragmentos e so depois procura coluna.

    A ordem importa: com a pagina fragmentada em uma palavra por linha, o
    detector de coluna veria dezenas de `x0` distintos e poderia achar uma
    coluna onde ha so espacamento de texto justificado.
    """
    return ordenar_colunas(juntar_fragmentos(linhas, largura_pagina), largura_pagina)


def _tamanho_do_corpo(linhas: Sequence[Linha]) -> float:
    """Moda do tamanho de fonte. E a referencia de "titulo" e de "nota".

    Moda e nao media: um livro com 3 paginas de nota de rodape em corpo 8 puxa a
    media pra baixo, mas a moda continua sendo o corpo do texto — que e sempre a
    maioria absoluta das linhas de um livro.
    """
    tamanhos = [round(ln.tamanho, 1) for ln in linhas if ln.tamanho > 0]
    if not tamanhos:
        return 0.0
    try:
        return statistics.mode(tamanhos)
    except statistics.StatisticsError:  # pragma: no cover - empate: qualquer um serve
        return statistics.median(tamanhos)


def _descartar_ruido(
    linhas: Sequence[Linha], tamanho_corpo: float, diag: dict[str, int]
) -> list[Linha]:
    recorrentes = achar_recorrentes(linhas)
    bordas = indices_de_borda(linhas)
    saida: list[Linha] = []
    for i, ln in enumerate(linhas):
        # DUAS guardas antes de descartar um numero solto, e as duas existem
        # por causa do mesmo erro: em romance classico o titulo do capitulo E
        # um numero sozinho ("I", "II", "XIV", ou "4" em livro moderno).
        # Descarta-lo apagaria o indice do livro inteiro.
        #   - so na borda da pagina: numero de pagina mora no topo ou no pe;
        #     titulo de capitulo mora no corpo, depois de um vao branco.
        #   - so em fonte de corpo: titulo vem em fonte maior.
        if e_numero_de_pagina(ln.texto):
            titulo = tamanho_corpo > 0 and ln.tamanho >= FONTE_TITULO * tamanho_corpo
            if i in bordas and not titulo:
                diag["numeros_de_pagina"] = diag.get("numeros_de_pagina", 0) + 1
                continue
        if i in bordas and _assinatura(ln.texto) in recorrentes:
            diag["cabecalhos_rodapes"] = diag.get("cabecalhos_rodapes", 0) + 1
            continue
        # Nota de rodape: fonte miuda E comecando por numero de chamada. As duas
        # condicoes juntas, porque fonte miuda sozinha tambem pega epigrafe e
        # legenda de figura, que sao texto que ele pode querer ouvir.
        if (
            tamanho_corpo > 0
            and 0 < ln.tamanho < FONTE_MIUDA * tamanho_corpo
            and re.match(r"^\s*[\[(]?\d{1,3}[\]).]?\s+\S", ln.texto)
        ):
            diag["notas_de_rodape"] = diag.get("notas_de_rodape", 0) + 1
            continue
        saida.append(ln)
    return saida


def _agrupar_em_paragrafos(linhas: Sequence[Linha]) -> list[list[Linha]]:
    larguras = [ln.largura for ln in linhas if ln.largura > 0]
    largura_mediana = statistics.median(larguras) if larguras else 0.0
    x0s = [ln.x0 for ln in linhas]
    # Quantil 25 e nao a mediana: a maioria das linhas comeca na margem, mas as
    # de primeira linha de paragrafo comecam recuadas. A margem e o piso.
    x0_corpo = statistics.median(sorted(x0s)[: max(1, len(x0s) // 2)]) if x0s else 0.0
    alturas = [ln.y1 - ln.y0 for ln in linhas if ln.y1 > ln.y0]
    altura_mediana = statistics.median(alturas) if alturas else 0.0
    folga_tipica = _folga_tipica(linhas, altura_mediana)

    grupos: list[list[Linha]] = []
    atual: list[Linha] = []
    for i, ln in enumerate(linhas):
        atual.append(ln)
        proxima = linhas[i + 1] if i + 1 < len(linhas) else None
        if _fim_de_paragrafo(
            ln, proxima, largura_mediana, x0_corpo, altura_mediana, folga_tipica
        ):
            grupos.append(atual)
            atual = []
    if atual:
        grupos.append(atual)
    return grupos


def _montar_blocos(
    grupos: Sequence[Sequence[Linha]], tamanho_corpo: float, diag: dict[str, int]
) -> list[Block]:
    blocos: list[Block] = []
    for grupo in grupos:
        texto = _costurar(grupo)
        texto = _MARCA_DE_NOTA.sub("", texto).strip()
        if not texto:
            continue
        tamanho = max((ln.tamanho for ln in grupo), default=0.0)
        kind = classificar_bloco(texto, tamanho, tamanho_corpo)
        if kind == "caption":
            diag["blocos_caption"] = diag.get("blocos_caption", 0) + 1
        blocos.append(
            Block(idx=len(blocos), kind=kind, text=texto, pagina=grupo[0].pagina)
        )
    diag["blocos"] = len(blocos)
    return blocos


def _costurar(grupo: Sequence[Linha]) -> str:
    """Junta as linhas de um paragrafo, de-hifenizando no caminho."""
    texto = ""
    for ln in grupo:
        if not texto:
            texto = ln.texto
            continue
        juntado = juntar_hifen(texto, ln.texto)
        texto = juntado if juntado is not None else f"{texto.rstrip()} {ln.texto.lstrip()}"
    return _ESPACOS.sub(" ", texto).strip()
