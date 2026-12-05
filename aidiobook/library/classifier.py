"""Classificador de livros: prosa / tecnico / scan / imagem.

E o que faz o app mostrar ~80 livros uteis em vez de 545 itens. Sem ele a
biblioteca dele e inutilizavel — o acervo e ~63 GB de manga/HQ/artbook contra
uns poucos GB de prosa.

O modulo e dividido em duas metades de proposito:

- `classificar(Amostra) -> Veredito` e **funcao pura**: entra um punhado de
  numeros, sai uma classe e o motivo. Roda em `pytest` sem arquivo nenhum.
- `analisar(caminho) -> Analise` e a metade suja, que abre o PDF com PyMuPDF.

A metrica canonica e **caracteres realmente extraidos por pagina**
(`page.get_text()`), nao tamanho de arquivo: um PDF de 40 MB pode ser um
romance com fontes embutidas, e um de 2 MB pode ser um scan sem uma letra.

## Duas regras que nao sao estilo

1. **Empate desempata pra MOSTRAR.** Errar pra `imagem` esconde um livro que
   ele queria ouvir, e ele nao tem como saber que sumiu. Errar pra `prosa` so
   poe um artbook na lista, que ele ignora em um segundo. Os custos nao sao
   simetricos, entao a duvida sempre cai pro lado visivel.
2. **Amostra o miolo, nunca so a primeira pagina.** O PLANO dizia "1a pagina +
   metadados"; isso esta errado e o M1 provou: a capa costuma ser imagem pura
   (classificaria todo romance como `scan`) e o Springer tinha 20 paginas de
   rosto antes do texto. Amostramos 5 paginas espalhadas em 10/30/50/70/90%.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

# Versao do classificador. Sobe quando um limiar ou uma regra muda; o scanner
# reclassifica sozinho o que foi julgado por uma versao mais velha, sem exigir
# que ele saiba pedir "re-escanear tudo".
#   1 -> primeira versao
#   2 -> `tecnico` passou a olhar figuras/pagina
#   3 -> limiar de figuras calibrado contra os PDFs reais (0,8 -> 0,3)
#   4 -> limiar de figuras recalibrado contra o ACERVO INTEIRO (0,3 -> 1,0):
#        0,3 estava no chao de ruido da amostragem, ver FIGURAS_TECNICO
#   5 -> o texto da amostra passa pelo `glifos` (recupera as letras de PDF cuja
#        fonte nao tem tabela de letras) e nasce a classe `ilegivel` pro que nem
#        assim tem salvacao. Os quadrados da pasta "Classicos", 2026-10-25: tres
#        deles estavam como `tecnico`, com "99% nao-alfabeticos".
VERSAO = 5

CLASSES = ("prosa", "tecnico", "scan", "imagem", "ilegivel", "desconhecido")

# Narravel = aparece na biblioteca por padrao (config/app.yaml mostrar_classes).
NARRAVEIS = ("prosa", "tecnico")

# --------------------------------------------------------------------------- #
#  Limiares — modulo-nivel para que os testes citem a constante, nao o numero
# --------------------------------------------------------------------------- #
PAGINAS_AMOSTRA = 5
CHARS_PROSA = 400  # chars/pagina a partir dos quais ha texto de verdade
CHARS_VAZIO = 50  # abaixo disso a pagina e imagem, nao texto
RAZAO_TECNICO = 0.25  # nao-alfabeticos (fora espaco) acima disso = formula/tabela
# Figuras por pagina. RECALIBRADO contra o acervo inteiro (545 PDFs), e a
# recalibragem corrigiu um erro de metodo meu: o valor antigo (0,3) vinha de
# TRES livros e caiu exatamente no chao de ruido da amostragem.
#
# O histograma dos 134 livros que dispararam com 0,3 tem pico em 0,4 — que e
# so o menor valor possivel acima do limiar, "2 figuras em 5 paginas". Isso
# nao mede o livro, mede quais paginas o sorteio pegou. A prova esta no
# resultado: LinearAlgebra, MathematicalPhysics e ProbabilityTheory cairam em
# `prosa`, enquanto "The Joy of Science" (divulgacao cientifica) caiu em
# `tecnico`. E cinco romances Vaga-Lume levaram aviso de formula.
#
# 1,0 = figura em TODA pagina amostrada. E o que da pra afirmar olhando cinco
# paginas, e sustenta a frase que a UI mostra. Mata o pico de ruido inteiro
# (0,4/0,6/0,8 = 41 livros, entre eles os cinco Vaga-Lume).
#
# LIMITE HONESTO: figura/pagina NAO separa "livro tecnico" de "romance" — so
# separa "denso de figura" de "nao denso". Um livro de algebra sem figura
# nenhuma vai continuar caindo em `prosa`, e isso e aceitavel: `prosa` e o
# lado que mostra o livro sem aviso. Separar por ASSUNTO exigiria ler o
# conteudo, ou seja, um LLM — que esta fora do projeto.
FIGURAS_TECNICO = 1.0
KB_PAGINA_IMAGEM = 250  # peso por pagina tipico de artbook/HQ colorido
COBERTURA_IMAGEM = 0.5  # fracao da pagina coberta por UMA imagem = pagina-imagem
# Acima disto a imagem E a pagina (fundo de scanner), nao uma figura dentro
# dela. Medido: o fundo do Springer da 1,09 (sangra fora da pagina) enquanto as
# figuras reais dele ficam em 0,23 e 0,29. Fica alto de proposito pra que uma
# figura grande de verdade continue contando como figura.
FUNDO_DE_PAGINA = 0.85
CHARS_TXT_AMOSTRA = 200_000  # teto de leitura de .txt (o acervo tem 6; ainda assim)
# Fracao dos caracteres uteis que e codigo cru (controle, U+FFFD): os quadrados.
# Os PDFs quebrados medidos davam 93-100% antes da recuperacao e 0% depois; um
# PDF bom da 0%. Qualquer valor no meio separa — 0,3 deixa folga pros dois lados.
RAZAO_EMBARALHADO = 0.3


@dataclass(frozen=True)
class Amostra:
    """Os numeros crus tirados do arquivo. Sem juizo de valor nenhum aqui."""

    paginas_total: int = 0
    paginas_amostradas: int = 0
    chars: int = 0  # total extraido nas paginas amostradas
    chars_uteis: int = 0  # idem, fora espaco em branco
    chars_nao_alfa: int = 0  # dos uteis, quantos nao sao letra
    chars_embaralhados: int = 0  # dos uteis, quantos sao codigo cru (os quadrados)
    bytes_arquivo: int = 0
    cobertura_imagem_max: float = 0.0  # 0..1, maior imagem vista / area da pagina
    paginas_com_imagem_cheia: int = 0
    imagem_cinza: bool = False  # a maior imagem e cinza/bilevel -> cheira a scan
    imagens: int = 0  # total de imagens nas paginas amostradas

    @property
    def chars_por_pagina(self) -> float:
        return self.chars / self.paginas_amostradas if self.paginas_amostradas else 0.0

    @property
    def razao_nao_alfa(self) -> float:
        return self.chars_nao_alfa / self.chars_uteis if self.chars_uteis else 0.0

    @property
    def razao_embaralhado(self) -> float:
        return self.chars_embaralhados / self.chars_uteis if self.chars_uteis else 0.0

    @property
    def kb_por_pagina(self) -> float:
        return (self.bytes_arquivo / 1024) / self.paginas_total if self.paginas_total else 0.0

    @property
    def imagens_por_pagina(self) -> float:
        return self.imagens / self.paginas_amostradas if self.paginas_amostradas else 0.0


@dataclass(frozen=True)
class Veredito:
    classe: str
    motivo: str  # legivel: sai na UI e no log, e e o que torna o erro auditavel


@dataclass(frozen=True)
class Analise:
    """O que um sniff completo devolve: classe + metadados, num open so."""

    veredito: Veredito
    amostra: Amostra
    titulo: str = ""
    autor: str = ""


# --------------------------------------------------------------------------- #
#  A decisao (pura)
# --------------------------------------------------------------------------- #
def classificar(a: Amostra) -> Veredito:
    """Classe de um livro a partir da amostra. Funcao pura — sem I/O, sem log."""
    if a.paginas_amostradas == 0:
        return Veredito("desconhecido", "nenhuma pagina pode ser lida")

    # 0. Antes de tudo: texto que existe mas nao e letra. Precisa vir primeiro
    # porque o resto das regras le esse lixo como "muito texto" e "quase tudo
    # nao-alfabetico" — e era assim que A Iliada virava `tecnico`, com a
    # etiqueta "formulas e figuras" num livro de poesia.
    if a.razao_embaralhado > RAZAO_EMBARALHADO:
        return Veredito(
            "ilegivel",
            f"{a.razao_embaralhado:.0%} do texto e codigo sem letra: o PDF nao diz qual "
            f"letra e cada simbolo (fonte sem tabela de caracteres)",
        )

    cpp = a.chars_por_pagina
    razao = a.razao_nao_alfa
    pagina_imagem = a.cobertura_imagem_max >= COBERTURA_IMAGEM
    pesado = a.kb_por_pagina > KB_PAGINA_IMAGEM

    # 1. Texto de sobra: e prosa. So resta separar romance de Springer.
    if cpp >= CHARS_PROSA:
        if razao > RAZAO_TECNICO:
            return Veredito(
                "tecnico",
                f"{cpp:.0f} chars/pagina, mas {razao:.0%} nao-alfabeticos "
                f"(formula/tabela/notacao)",
            )
        # Figura em toda pagina amostrada: o texto vive remetendo a ela ("ver
        # Figura 1-5"), e isso em audio e insuportavel. A razao de caracteres
        # NAO pega esse caso, porque paragrafo de livro tecnico continua sendo
        # paragrafo de prosa — os dois sinais existem justamente por serem
        # independentes um do outro.
        if a.imagens_por_pagina >= FIGURAS_TECNICO:
            return Veredito(
                "tecnico",
                f"{cpp:.0f} chars/pagina, mas {a.imagens_por_pagina:.1f} figuras por pagina",
            )
        return Veredito("prosa", f"{cpp:.0f} chars/pagina, {razao:.0%} nao-alfabeticos")

    # 2. Praticamente sem texto: e imagem. Artbook ou livro escaneado?
    if cpp < CHARS_VAZIO:
        if not pagina_imagem:
            return Veredito(
                "desconhecido",
                f"so {cpp:.0f} chars/pagina e nenhuma imagem cobrindo a pagina "
                f"(PDF vazio, protegido ou so vetores?)",
            )
        # Cinza/bilevel e o sinal forte de pagina escaneada de livro; artbook e
        # HQ sao coloridos. O peso por pagina sozinho nao serve: scan de 300 dpi
        # tambem passa de 250 KB/pagina, e chamar scan de `imagem` ESCONDE o
        # livro — exatamente o erro que nao pode acontecer.
        if a.imagem_cinza:
            return Veredito("scan", f"pagina-imagem cinza, so {cpp:.0f} chars/pagina — pede OCR")
        if pesado:
            return Veredito(
                "imagem",
                f"pagina-imagem colorida de {a.kb_por_pagina:.0f} KB, "
                f"so {cpp:.0f} chars/pagina (artbook/HQ)",
            )
        return Veredito("scan", f"pagina-imagem, so {cpp:.0f} chars/pagina — pede OCR")

    # 3. Zona ambigua (CHARS_VAZIO..CHARS_PROSA). Texto pouco mas existente.
    if pagina_imagem:
        # Scan cuja camada de texto e ruim (OCR velho, marca d'agua): mandar
        # pro OCR e melhor do que narrar texto pela metade.
        return Veredito(
            "scan",
            f"pagina-imagem com camada de texto fraca ({cpp:.0f} chars/pagina) — pede OCR",
        )
    if razao > RAZAO_TECNICO:
        return Veredito(
            "tecnico", f"texto esparso ({cpp:.0f} chars/pagina) e {razao:.0%} nao-alfabeticos"
        )
    # Poesia, livro infantil, fonte grande, muito dialogo. Pouco texto nao e
    # defeito — e visivel por padrao (ver a regra 1 do docstring do modulo).
    return Veredito("prosa", f"texto esparso ({cpp:.0f} chars/pagina), mas e texto")


def paginas_da_amostra(n_paginas: int, quantas: int = PAGINAS_AMOSTRA) -> list[int]:
    """Indices espalhados pelo miolo: 10/30/50/70/90% para `quantas=5`.

    Nunca comeca em 0. Capa, folha de rosto e ficha catalografica sao imagem ou
    quase-vazio e envenenariam a media — foi assim que o probe do M1 leu 5
    paginas do Springer e trouxe so o sumario.
    """
    if n_paginas <= 0:
        return []
    if n_paginas <= quantas:
        return list(range(n_paginas))
    fracoes = ((i + 0.5) / quantas for i in range(quantas))
    return sorted({min(n_paginas - 1, int(f * n_paginas)) for f in fracoes})


def contar_texto(texto: str) -> tuple[int, int, int]:
    """`(chars, uteis, nao_alfa)`.

    Espaco em branco entra em `chars` (e a metrica de densidade da pagina) mas
    fica fora de `uteis`. Tem que ficar: espaco e ~18% de prosa normal, e se
    contasse como "nao-alfabetico" todo romance passaria de RAZAO_TECNICO.
    """
    uteis = 0
    nao_alfa = 0
    for ch in texto:
        if ch.isspace():
            continue
        uteis += 1
        if not ch.isalpha():
            nao_alfa += 1
    return len(texto), uteis, nao_alfa


# --------------------------------------------------------------------------- #
#  O sniff (I/O)
# --------------------------------------------------------------------------- #
def analisar(caminho: Path, tamanho: int | None = None) -> Analise:
    """Sniff completo de um arquivo: classe + titulo + autor, com um open so.

    Nunca levanta: arquivo corrompido, protegido por senha ou meio copiado
    vira `desconhecido` com o motivo escrito. Um PDF ruim no meio de 545 nao
    pode interromper o scan.
    """
    ext = caminho.suffix.lower()
    if ext == ".pdf":
        return _analisar_pdf(caminho, tamanho)
    if ext == ".txt":
        return _analisar_txt(caminho, tamanho)
    if ext == ".epub":
        # EPUB e HTML reflowavel: sempre tem texto e sempre tem indice. Nao ha
        # o que sniffar. O parse de verdade e do M3 (ebooklib).
        return Analise(
            veredito=Veredito("prosa", "epub: texto reflowavel, sempre narravel"),
            amostra=Amostra(bytes_arquivo=tamanho or 0),
            titulo=_titulo_de_arquivo(caminho),
        )
    return Analise(
        veredito=Veredito("desconhecido", f"extensao {ext} sem sniff implementado"),
        amostra=Amostra(bytes_arquivo=tamanho or 0),
        titulo=_titulo_de_arquivo(caminho),
    )


_mupdf_calado = False


def calar_mupdf(fitz) -> None:  # noqa: ANN001 - modulo fitz
    """Tira do stderr o ruido que o MuPDF escreve no nivel do C.

    Varrer o acervo dele imprime dezenas de "cmsOpenProfileFromMem failed" e
    "cycle in page tree" — mensagens que nem dizem de qual arquivo vieram,
    porque saem do C direto pro descritor 2, longe do `logging`.

    Nao e perda de diagnostico: PDF quebrado ja e reportado com nome de arquivo
    no `log.warning` logo abaixo, e esses avisos especificos sao de PDFs que
    foram lidos e classificados sem problema nenhum. O que se perde e so a
    poluicao que faria ele achar que o programa quebrou.
    """
    global _mupdf_calado
    if _mupdf_calado:
        return
    _mupdf_calado = True
    try:
        fitz.TOOLS.mupdf_display_errors(False)
    except Exception as erro:  # noqa: BLE001 - API varia entre versoes do PyMuPDF
        log.debug("nao deu pra silenciar o MuPDF: %s", erro)


def _analisar_pdf(caminho: Path, tamanho: int | None) -> Analise:
    from aidiobook.library import metadata

    try:
        import fitz  # PyMuPDF
    except ImportError:  # pragma: no cover - dependencia de base
        return Analise(Veredito("desconhecido", "PyMuPDF nao instalado"), Amostra())

    calar_mupdf(fitz)
    bytes_arquivo = tamanho if tamanho is not None else _tamanho(caminho)
    try:
        doc = fitz.open(caminho)
    except Exception as erro:  # noqa: BLE001 - PyMuPDF levanta varios tipos
        log.warning("nao abriu %s: %s", caminho.name, erro)
        return Analise(
            Veredito("desconhecido", f"nao foi possivel abrir: {type(erro).__name__}"),
            Amostra(bytes_arquivo=bytes_arquivo),
            titulo=_titulo_de_arquivo(caminho),
        )

    try:
        if doc.needs_pass:
            return Analise(
                Veredito("desconhecido", "PDF protegido por senha"),
                Amostra(paginas_total=doc.page_count, bytes_arquivo=bytes_arquivo),
                titulo=_titulo_de_arquivo(caminho),
            )
        amostra = _amostrar(doc, bytes_arquivo)
        titulo, autor = metadata.de_documento(doc, caminho)
    finally:
        doc.close()

    return Analise(classificar(amostra), amostra, titulo=titulo, autor=autor)


def _amostrar(doc, bytes_arquivo: int) -> Amostra:  # noqa: ANN001 - fitz.Document
    from aidiobook.library import glifos

    traduz = glifos.Decodificador(doc)
    total = doc.page_count
    indices = paginas_da_amostra(total)

    chars = uteis = nao_alfa = embaralhados = lidas = com_imagem = figuras = 0
    cobertura_max = 0.0
    cinza = False

    for i in indices:
        try:
            pagina = doc.load_page(i)
            # O MESMO texto que o leitor vai narrar, e nao o `get_text()` cru:
            # classificar pelo cru e dizer "ilegivel" de um livro que o leitor
            # le direito (ver `library/glifos.py`).
            texto = traduz.texto_da_pagina(pagina)
            c, u, n = contar_texto(texto)
        except Exception as erro:  # noqa: BLE001
            log.debug("pagina %d ilegivel: %s", i, erro)
            continue

        lidas += 1
        chars += c
        uteis += u
        nao_alfa += n
        embaralhados += glifos.contar_embaralhados(texto)

        cobertura, e_cinza, n_figuras = _imagens_da_pagina(pagina)
        figuras += n_figuras
        if cobertura >= COBERTURA_IMAGEM:
            com_imagem += 1
        if cobertura > cobertura_max:
            cobertura_max = cobertura
            cinza = e_cinza

    return Amostra(
        paginas_total=total,
        paginas_amostradas=lidas,
        chars=chars,
        chars_uteis=uteis,
        chars_nao_alfa=nao_alfa,
        chars_embaralhados=embaralhados,
        bytes_arquivo=bytes_arquivo,
        cobertura_imagem_max=cobertura_max,
        paginas_com_imagem_cheia=com_imagem,
        imagem_cinza=cinza,
        imagens=figuras,
    )


def _imagens_da_pagina(pagina) -> tuple[float, bool, int]:  # noqa: ANN001 - fitz.Page
    """`(cobertura da maior imagem, ela e cinza/bilevel?, quantas FIGURAS)`.

    Duas medidas diferentes que nao podem ser confundidas:

    - **cobertura** separa `scan`/`imagem` de texto. Cinza/bilevel e o que
      distingue livro escaneado (scanner de romance produz cinza) de artbook
      (colorido) — e o unico sinal barato entre "precisa de OCR" e "esconder".
    - **figuras** so conta imagem abaixo de `FUNDO_DE_PAGINA`. A imagem que
      cobre a pagina inteira e o fundo do scanner, nao uma figura; sem essa
      exclusao, todo PDF escaneado com camada de OCR boa (o Springer do acervo
      dele e um) seria marcado `tecnico` por causa do proprio scan.
    """
    rect = pagina.rect
    area_pagina = abs(rect.width * rect.height)
    if area_pagina <= 0:
        return 0.0, False, 0

    try:
        infos = pagina.get_image_info()
    except Exception:  # noqa: BLE001
        return 0.0, False, 0

    melhor = 0.0
    cinza = False
    figuras = 0
    for info in infos:
        x0, y0, x1, y1 = info.get("bbox", (0, 0, 0, 0))
        fracao = abs((x1 - x0) * (y1 - y0)) / area_pagina
        if fracao < FUNDO_DE_PAGINA:
            figuras += 1
        if fracao > melhor:
            melhor = fracao
            # colorspace: 1 componente = cinza; bpc 1 = preto-e-branco.
            cinza = int(info.get("colorspace", 3)) <= 1 or int(info.get("bpc", 8)) == 1
    return min(melhor, 1.0), cinza, figuras


def _analisar_txt(caminho: Path, tamanho: int | None) -> Analise:
    bytes_arquivo = tamanho if tamanho is not None else _tamanho(caminho)
    try:
        # utf-8 com errors="replace": .txt de acervo costuma ser cp1252 ou
        # latin-1 e o objetivo aqui e contar caracteres, nao preservar acento.
        texto = caminho.read_text(encoding="utf-8", errors="replace")[:CHARS_TXT_AMOSTRA]
    except OSError as erro:
        return Analise(
            Veredito("desconhecido", f"nao foi possivel ler: {erro.strerror}"),
            Amostra(bytes_arquivo=bytes_arquivo),
            titulo=_titulo_de_arquivo(caminho),
        )

    chars, uteis, nao_alfa = contar_texto(texto)
    # .txt nao tem pagina; tratamos o arquivo inteiro como uma "pagina" so pra
    # reaproveitar a mesma funcao de decisao.
    amostra = Amostra(
        paginas_total=1,
        paginas_amostradas=1,
        chars=chars,
        chars_uteis=uteis,
        chars_nao_alfa=nao_alfa,
        bytes_arquivo=bytes_arquivo,
    )
    return Analise(classificar(amostra), amostra, titulo=_titulo_de_arquivo(caminho))


def _tamanho(caminho: Path) -> int:
    try:
        return caminho.stat().st_size
    except OSError:
        return 0


def _titulo_de_arquivo(caminho: Path) -> str:
    from aidiobook.library import metadata

    return metadata.titulo_de_arquivo(caminho)
