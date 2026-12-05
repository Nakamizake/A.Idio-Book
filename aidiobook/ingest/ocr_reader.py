"""PDF escaneado -> `Document`, passando a pagina por OCR. **Modulo do M8.**

## O que este leitor NAO faz

Ele nao tem heuristica de limpeza nenhuma. O trabalho aqui termina em
`list[Linha]`, igual ao `pdf_reader` — e daquele ponto em diante e o mesmo
`cleaner`, o mesmo `segmenter`, o mesmo `montagem.montar`. Livro escaneado tem
os MESMOS problemas de PDF digital (cabecalho repetido, linha curta que nao e
fim de paragrafo, palavra partida no fim da linha, capitular), e escrever uma
segunda limpeza aqui seria manter duas copias de nove heuristicas que levaram o
M3 inteiro pra calibrar. Se algo so aparece em OCR, o lugar e o `cleaner`, com
o sinal geometrico que o distingue.

Por isso o unico dado que o motor de OCR precisa entregar e **palavra +
caixa + confianca**: com a caixa, a linha reconhecida vira uma `Linha` de
verdade — com `x0` (recuo!), `x1` (linha curta!) e altura (titulo!) —, e as
heuristicas funcionam sem saber que o texto veio de uma imagem.

## Pagina a pagina, nao livro a livro

Se a pagina JA tem camada de texto, ela nao passa por OCR. Isso nao e
otimizacao: o acervo dele tem livro misto (o Springer e um scan **com** camada
de OCR embutida, medido no M2 em 1.825 chars/pagina), e re-OCRar uma pagina que
ja tem texto bom troca um texto correto por um pior, gastando 1-3 s pra isso.

## O motor fica atras de um `Protocol`, e o motivo nao e teste

O padrao (`por+eng` no Tesseract) foi escolhido pela maturidade do portugues, e
o PLANO deixou explicito que os motores ONNX (RapidOCR, OnnxTR) so seriam
avaliados **medindo** a taxa de erro numa pagina real dele. Trocar o motor
depois dessa medicao precisa ser uma linha, nao uma reescrita — e, de quebra,
`MotorFalso` nos testes evita que a suite dependa de um binario de 80 MB.

## Peso (restricao nº 2)

OCR e a coisa mais pesada do projeto. O teto de threads do Tesseract e
`OMP_THREAD_LIMIT`, e ele e lido do MESMO `performance.yaml` que ja limita o
ORT — ter dois tetos com nomes diferentes seria a maneira mais facil de o app
comer a maquina dele sem ninguem notar.
"""

from __future__ import annotations

import logging
import os
import statistics
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from aidiobook.ingest import cleaner, montagem, ocr_pos
from aidiobook.ingest.base import Document, Linha
from aidiobook.ingest.pdf_reader import indice, linhas_da_pagina

log = logging.getLogger(__name__)

EXTENSOES = (".pdf",)

PONTOS_POR_POLEGADA = 72.0

# Abaixo disto a pagina e tratada como imagem pura. Uma pagina de prosa tem
# ~1.800 caracteres; o que aparece numa pagina escaneada "sem texto" e o
# numero de pagina solto que algum programa deixou pra tras.
MIN_CHARS_CAMADA = 50

# De quantas em quantas paginas o log conta o progresso. Um livro de 300
# paginas leva ~10 min, e um log mudo por 10 min e indistinguivel de travado.
PAGINAS_POR_AVISO = 10


@dataclass(frozen=True)
class Palavra:
    """Uma palavra reconhecida, em PIXELS da imagem renderizada.

    `linha` e o agrupamento que o motor ja fez (o Tesseract entrega
    bloco/paragrafo/linha na TSV, e o motor ONNX reconhece linha inteira de
    uma vez). Reagrupar por coordenada aqui seria refazer, pior, um trabalho
    que o motor ja fez melhor — ele viu a imagem.
    """

    texto: str
    x0: float
    y0: float
    x1: float
    y1: float
    confianca: float  # 0..100
    linha: int


class MotorDeOcr(Protocol):
    """O que este leitor precisa de um motor de OCR. So isto."""

    def reconhecer(self, png: bytes, *, idiomas: str) -> list[Palavra]: ...


def disponivel() -> bool:
    """Da pra fazer OCR nesta maquina? (nao carrega modelo — so confere)

    Duas metades independentes: o binario, que vem no instalador do modulo, e
    o `pytesseract`, que vem no ambiente Python. Instalacao pela metade e o
    caso real (o `registry` ja avisa no log), e "modulo presente e nao
    funciona" tem que ser detectavel sem levantar excecao na cara dele.
    """
    try:
        import pytesseract  # noqa: F401
    except ImportError:
        return False
    return MotorTesseract.binario().is_file()


class OcrPdfReader:
    """Leitor de PDF escaneado. Ver `base.DocumentReader`."""

    def __init__(self, motor: MotorDeOcr | None = None) -> None:
        self._motor = motor

    @staticmethod
    def suporta(caminho: Path) -> bool:
        return caminho.suffix.lower() in EXTENSOES

    def ler(
        self,
        caminho: Path,
        *,
        book_id: str = "",
        pronuncias: tuple[tuple[str, str], ...] = (),
        progresso: Callable[[int, int], None] | None = None,
    ) -> Document:
        import fitz

        from aidiobook.library import classifier, metadata
        from aidiobook.settings import load_config

        cfg = load_config().desempenho.ocr
        motor = self._motor if self._motor is not None else MotorTesseract(cfg)

        classifier.calar_mupdf(fitz)
        diag: dict[str, int] = {
            "paginas_com_texto": 0,
            "paginas_ocradas": 0,
            "palavras_duvidosas": 0,
        }
        linhas: list[Linha] = []
        largura = 0.0

        with fitz.open(caminho) as doc:
            if doc.needs_pass:
                log.warning("%s esta protegido por senha", caminho.name)
                return Document(book_id=book_id, title=caminho.stem)

            titulo, autor = metadata.de_documento(doc, caminho)
            total = doc.page_count
            for numero in range(total):
                try:
                    pagina = doc.load_page(numero)
                    dados = pagina.get_text("dict")
                except Exception as erro:  # noqa: BLE001 - uma pagina ruim nao para o livro
                    log.debug("pagina %d ilegivel em %s: %s", numero, caminho.name, erro)
                    continue

                largura = max(largura, float(dados.get("width") or pagina.rect.width))
                if _tem_camada_de_texto(dados):
                    diag["paginas_com_texto"] += 1
                    linhas.extend(linhas_da_pagina(dados, numero))
                else:
                    diag["paginas_ocradas"] += 1
                    linhas.extend(_ocr_da_pagina(motor, pagina, numero, cfg, diag))

                if progresso is not None:
                    progresso(numero + 1, total)
                if (numero + 1) % PAGINAS_POR_AVISO == 0:
                    log.info("OCR de %s: %d/%d paginas", caminho.name, numero + 1, total)

            toc = indice(doc)

        diag["linhas_cruas"] = len(linhas)
        diag["paginas"] = max((ln.pagina for ln in linhas), default=0) + 1
        blocos = cleaner.limpar(linhas, largura_pagina=largura, diagnostico=diag)
        if not blocos:
            log.warning("o OCR de %s nao rendeu texto nenhum", caminho.name)

        return montagem.montar(
            blocos,
            book_id=book_id,
            titulo=titulo,
            autor=autor,
            toc=toc,
            pronuncias=pronuncias,
            diagnostico=diag,
        )


def _tem_camada_de_texto(dados: dict) -> bool:
    chars = 0
    for bloco in dados.get("blocks", ()):
        for linha in bloco.get("lines", ()):
            for span in linha.get("spans", ()):
                chars += len(span.get("text", "").strip())
                if chars >= MIN_CHARS_CAMADA:
                    return True
    return False


def _ocr_da_pagina(motor, pagina, numero: int, cfg, diag: dict[str, int]) -> list[Linha]:  # noqa: ANN001
    """Renderiza a pagina e devolve as linhas reconhecidas, ja em PONTOS."""
    import fitz

    try:
        # Cinza: o `classifier` ja mediu que scan de livro E cinza, e cor
        # triplica a imagem sem acrescentar sinal nenhum pro OCR.
        pix = pagina.get_pixmap(dpi=cfg.dpi, colorspace=fitz.csGRAY)
        png = pix.tobytes("png")
        palavras = motor.reconhecer(png, idiomas=cfg.idiomas)
    except Exception as erro:  # noqa: BLE001 - uma pagina ruim nao para o livro
        log.warning("OCR falhou na pagina %d: %s", numero, erro)
        return []

    return montar_linhas(
        palavras,
        pagina=numero,
        dpi=cfg.dpi,
        confianca_minima=cfg.confianca_minima,
        diagnostico=diag,
    )


def montar_linhas(
    palavras: list[Palavra],
    *,
    pagina: int,
    dpi: int,
    confianca_minima: int = 0,
    diagnostico: dict[str, int] | None = None,
) -> list[Linha]:
    """Palavras em pixels -> `Linha` em pontos, na ordem de leitura.

    ## Por que converter pra pontos

    O `cleaner` compara recuo, largura de linha e folga vertical contra a
    **largura da pagina**, que vem do PyMuPDF em pontos. Misturar pixel de
    300 dpi com ponto faria toda linha parecer 4,17x mais larga que a pagina —
    e as heuristicas nao levantariam erro nenhum, so decidiriam tudo errado.

    ## O que acontece com palavra de baixa confianca

    Ela **fica**, e so e contada. Jogar fora palavra que o motor leu mal deixa
    buraco no meio da frase, e frase com buraco e pior de ouvir do que frase
    com uma palavra errada — o ouvido dele corrige a segunda e nao a primeira.
    O unico descarte e o ruido que nao e palavra (ver `ocr_pos`).
    """
    escala = PONTOS_POR_POLEGADA / float(dpi)
    grupos: dict[int, list[Palavra]] = {}
    for p in palavras:
        if not p.texto.strip():
            continue
        if confianca_minima and p.confianca < confianca_minima and diagnostico is not None:
            diagnostico["palavras_duvidosas"] = diagnostico.get("palavras_duvidosas", 0) + 1
        grupos.setdefault(p.linha, []).append(p)

    saida: list[Linha] = []
    for _, palavras_da_linha in sorted(grupos.items(), key=lambda kv: _topo(kv[1])):
        ordenadas = sorted(palavras_da_linha, key=lambda p: p.x0)
        texto = ocr_pos.arrumar(" ".join(p.texto for p in ordenadas))
        if not texto:
            continue
        saida.append(
            Linha(
                texto=texto,
                pagina=pagina,
                x0=min(p.x0 for p in ordenadas) * escala,
                y0=min(p.y0 for p in ordenadas) * escala,
                x1=max(p.x1 for p in ordenadas) * escala,
                y1=max(p.y1 for p in ordenadas) * escala,
                # A altura da caixa e o unico "tamanho de fonte" que existe num
                # scan, e a MEDIANA porque uma unica palavra com acento alto ou
                # com um risco colado esticaria a media e faria a linha virar
                # titulo (mesmo cuidado do `_tamanho_dominante` do pdf_reader).
                tamanho=statistics.median([p.y1 - p.y0 for p in ordenadas]) * escala,
            )
        )
    return saida


def _topo(palavras: list[Palavra]) -> tuple[float, float]:
    """Ordem de leitura: de cima pra baixo, e da esquerda pra direita no empate."""
    return (min(p.y0 for p in palavras), min(p.x0 for p in palavras))


# --------------------------------------------------------------------------- #
#  O motor padrao: Tesseract
# --------------------------------------------------------------------------- #
class MotorTesseract:
    """`por+eng` via `pytesseract`, com o binario vindo de `modules/ocr/`.

    O binario NAO e procurado no PATH: o modulo e um instalador separado que
    escreve numa pasta conhecida, e depender do PATH faria o app funcionar na
    maquina de quem instalou o Tesseract por fora e falhar na dele — que e o
    contrario de "instalar o modulo liga a capacidade, sem configurar nada".
    """

    def __init__(self, cfg) -> None:  # noqa: ANN001 - settings.OcrCfg
        from aidiobook.paths import dir_modulos

        self._cfg = cfg
        self._tessdata = dir_modulos() / "ocr" / "tessdata"
        import pytesseract

        pytesseract.pytesseract.tesseract_cmd = str(self.binario())
        self._pytesseract = pytesseract

    @staticmethod
    def binario() -> Path:
        from aidiobook.paths import dir_modulos

        nome = "tesseract.exe" if os.name == "nt" else "tesseract"
        return dir_modulos() / "ocr" / nome

    def reconhecer(self, png: bytes, *, idiomas: str) -> list[Palavra]:
        import io

        from PIL import Image
        from pytesseract import Output

        # Estas duas variaveis sao a restricao nº 2 chegando ao Tesseract: sem
        # `OMP_THREAD_LIMIT` ele usa todos os nucleos, exatamente como o ORT
        # fazia antes do `resources.criar_sessao`.
        antigo = {k: os.environ.get(k) for k in ("OMP_THREAD_LIMIT", "TESSDATA_PREFIX")}
        os.environ["OMP_THREAD_LIMIT"] = str(self._cfg.threads)
        os.environ["TESSDATA_PREFIX"] = str(self._tessdata)
        try:
            with Image.open(io.BytesIO(png)) as img:
                dados = self._pytesseract.image_to_data(
                    img,
                    lang=idiomas,
                    output_type=Output.DICT,
                    # `--oem 1` = so a rede LSTM (o motor legado de 2016 e pior
                    # em portugues); `--psm 3` = deixa ele achar as colunas.
                    config="--oem 1 --psm 3",
                )
        finally:
            for k, v in antigo.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        return _da_tsv(dados)


def _da_tsv(dados: dict) -> list[Palavra]:
    """A TSV do Tesseract -> `Palavra`. O agrupamento de linha e dele, nao nosso."""
    saida: list[Palavra] = []
    chaves = ("block_num", "par_num", "line_num")
    ids: dict[tuple, int] = {}
    for i, texto in enumerate(dados.get("text", ())):
        if not str(texto).strip():
            continue
        chave = tuple(int(dados[c][i]) for c in chaves)
        linha = ids.setdefault(chave, len(ids))
        x, y = float(dados["left"][i]), float(dados["top"][i])
        saida.append(
            Palavra(
                texto=str(texto),
                x0=x,
                y0=y,
                x1=x + float(dados["width"][i]),
                y1=y + float(dados["height"][i]),
                # -1 e o que ele devolve pras linhas de estrutura; virar 0 aqui
                # evita que um `-1` conte como "abaixo do limiar" e infle o
                # diagnostico de palavras duvidosas.
                confianca=max(0.0, float(dados["conf"][i])),
                linha=linha,
            )
        )
    return saida
