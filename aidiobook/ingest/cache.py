"""`Document` <-> JSON gzip em disco. O que faz reabrir um livro ser instantaneo.

Extrair e limpar o `ulysses.pdf` (1.305 paginas) custa dezenas de segundos. Com
cache, reabrir custa milissegundos. Isso nao e conforto: sem ele, voltar pra
biblioteca e escolher outro livro travaria a UI toda vez.

## A chave inclui `parser_version`

`{book_id}.{parser_version}.json.gz`. Melhorar uma heuristica do `cleaner` sobe
o `PARSER_VERSAO` e **invalida tudo automaticamente** — ninguem precisa lembrar
de limpar nada, e nao existe o cenario pior de todos: uma correcao que parece
nao ter funcionado porque o cache velho continua sendo servido.

Arquivo de versao antiga nao e apagado sozinho; `limpar_antigos()` faz isso sob
pedido. Apagar na hora tornaria impossivel voltar atras numa heuristica ruim.

## ⚠️ Para livro OCRado, este cache e a UNICA copia do texto

O PDF `scan` nao tem camada de texto: refazer o OCR custa horas de CPU. Apagar
o cache de um livro desses **destroi trabalho**, nao "libera espaco". Por isso
`e_de_ocr` viaja junto no JSON — a tela de manutencao (M6) precisa saber quais
arquivos avisar antes de limpar. O cache de audio (`paths.dir_cache_audio`) e o
oposto: descartavel, porque re-sintetizar custa segundos.

## A invalidacao que NAO sobe o `PARSER_VERSAO` (2026-10-25)

A recuperacao de letras por glifo (`library/glifos.py`) muda o texto de ~8
livros e deixa os outros identicos. Subir o `PARSER_VERSAO` invalidaria o
parse — e, como a versao do parser faz parte do CAMINHO do cache de audio, todo
o audio ja narrado de todos os livros iria fora junto, por nada.

Entao o parse novo ganha o campo `glifos`, e `ler` descarta so o parse antigo
(sem o campo) cujo texto e codigo cru — e o audio DAQUELE livro, porque o
indice de audio enderecado por `ord` passaria a servir o som do texto quebrado
para as frases novas. Livro OCRado nunca entra nisso: o texto dele nao veio de
fonte nenhuma, e o cache e a unica copia.
"""

from __future__ import annotations

import gzip
import json
import logging
from dataclasses import replace
from pathlib import Path

from aidiobook.ingest import normalize
from aidiobook.ingest.base import PARSER_VERSAO, Block, Chapter, Document, Sentence
from aidiobook.paths import dir_cache_audio, dir_cache_parse

log = logging.getLogger(__name__)

SUFIXO = ".json.gz"
# 6 e o default do gzip. Vale medir no M6: o JSON de um livro e altamente
# repetitivo e comprime muito bem, entao nivel 1 provavelmente da quase o mesmo
# tamanho em uma fracao do tempo. Nao chuto — fica registrado como medicao.
COMPRESSAO = 6

# Versao da recuperacao de letras por glifo. Parse gravado antes dela (sem o
# campo) e com texto embaralhado e descartado em `ler` — ver o topo.
GLIFOS = 1
# Quantos caracteres de frase olhar pra decidir se o texto e codigo cru. Os
# livros quebrados medidos eram >90% lixo do inicio ao fim; nao precisa ler
# o livro inteiro pra saber.
_AMOSTRA_EMBARALHADO = 20_000


def caminho_de(book_id: str, versao: int = PARSER_VERSAO, raiz: Path | None = None) -> Path:
    base = raiz or dir_cache_parse()
    return base / f"{book_id}.{versao}{SUFIXO}"


def gravar(doc: Document, *, raiz: Path | None = None, e_de_ocr: bool = False) -> Path | None:
    """Grava o `Document`. Devolve o caminho, ou `None` se nao deu.

    Falhar aqui nao pode derrubar nada: cache e otimizacao. Disco cheio ou
    permissao negada viram um aviso no log e o livro continua sendo lido — so
    mais devagar da proxima vez.
    """
    if not doc.book_id:
        log.debug("documento sem book_id nao vai pro cache")
        return None

    destino = caminho_de(doc.book_id, doc.parser_version, raiz)
    try:
        destino.parent.mkdir(parents=True, exist_ok=True)
        dados = json.dumps(para_dict(doc, e_de_ocr=e_de_ocr), ensure_ascii=False)
        # Escreve em temporario e renomeia: interromper no meio (fechar o app,
        # queda de energia) deixaria um .json.gz truncado que so daria erro na
        # proxima abertura. `replace` e atomico no mesmo volume.
        temporario = destino.with_suffix(".tmp")
        with gzip.open(temporario, "wt", encoding="utf-8", compresslevel=COMPRESSAO) as fh:
            fh.write(dados)
        temporario.replace(destino)
    except OSError as erro:
        log.warning("nao deu pra gravar o cache de %s: %s", doc.book_id, erro)
        return None
    return destino


def ler(
    book_id: str,
    *,
    raiz: Path | None = None,
    pronuncias: tuple[tuple[str, str], ...] = (),
) -> Document | None:
    """Le o `Document` da versao ATUAL do parser, ou `None`.

    `pronuncias` nao entra na CHAVE do arquivo — entra no `speech`, que e
    recalculado aqui. Ver `refazer_fala`.
    """
    origem = caminho_de(book_id, PARSER_VERSAO, raiz)
    if not origem.exists():
        return None
    try:
        with gzip.open(origem, "rt", encoding="utf-8") as fh:
            dados = json.load(fh)
    except (OSError, gzip.BadGzipFile, json.JSONDecodeError, EOFError) as erro:
        # Cache corrompido e um nao-evento: apaga e reparseia.
        log.warning("cache de %s ilegivel (%s); vai reparsear", book_id, erro)
        origem.unlink(missing_ok=True)
        return None
    if _quebrado_de_antes_dos_glifos(dados):
        log.info(
            "cache de %s tem texto embaralhado de antes da recuperacao por glifo; "
            "vai reparsear (e descartar o audio desse livro)",
            book_id,
        )
        origem.unlink(missing_ok=True)
        descartar_audio(book_id)
        return None
    doc = de_dict(dados)
    refazer_fala(doc, pronuncias)
    return doc


def _quebrado_de_antes_dos_glifos(dados: dict) -> bool:
    """Parse antigo (sem `glifos`), nao-OCR, cujo texto e codigo cru?"""
    if int(dados.get("glifos", 0)) >= GLIFOS or dados.get("ocr"):
        return False
    from aidiobook.library import glifos
    from aidiobook.library.classifier import RAZAO_EMBARALHADO

    pedacos: list[str] = []
    total = 0
    for cap in dados.get("caps", ()):
        for bloco in cap.get("b", ()):
            for frase in bloco.get("s", ()):
                pedacos.append(str(frase[1]))
                total += len(pedacos[-1])
                if total >= _AMOSTRA_EMBARALHADO:
                    break
    texto = "".join(pedacos)
    uteis = sum(1 for c in texto if not c.isspace())
    return bool(uteis) and glifos.contar_embaralhados(texto) / uteis > RAZAO_EMBARALHADO


def descartar_audio(book_id: str) -> None:
    """Apaga `cache/audio/<book_id>` — e so isso.

    Os MP3 que ele mandou GUARDAR moram em `paths.dir_export()`, fora daqui, e
    nao sao tocados. O `book_id` e conferido antes de virar caminho: e um hash
    hexadecimal, e qualquer coisa com separador ou `..` aqui apagaria outra
    pasta.
    """
    import re
    import shutil

    if not re.fullmatch(r"[0-9A-Za-z_-]+", book_id or ""):
        log.warning("book_id estranho, nao apago audio nenhum: %r", book_id)
        return
    raiz = dir_cache_audio().resolve()
    alvo = (raiz / book_id).resolve()
    if alvo.parent != raiz or not alvo.is_dir():
        return
    shutil.rmtree(alvo, ignore_errors=True)


def refazer_fala(doc: Document, pronuncias: tuple[tuple[str, str], ...]) -> None:
    """Recalcula o `speech` de cada frase com o dicionario de pronuncia ATUAL.

    ## Por que isto existe

    `speech` e dado DERIVADO: `text` + idioma + dicionario de pronuncia. O cache
    guardava o resultado numa chave (`book_id` + versao do parser) que **nao
    inclui o dicionario**. Consequencia: quem ja tinha aberto o livro uma vez
    nunca mais via uma pronuncia nova valer. A tela promete "vale no proximo
    livro que voce abrir" e a promessa era falsa justamente pros livros que ele
    estava usando (relatado em 2026-09-25: ele cadastrou uma troca, reabriu, e o
    app falou a palavra original).

    ## Por que recalcular em vez de por o dicionario na chave

    Porque pra livro OCRado **o cache de parse e a unica copia do texto** (ver o
    aviso no topo deste modulo e em `paths.MAPA`): trocar a chave orfanaria
    horas de OCR a cada palavra que ele cadastrasse. Recalcular nao toca no
    arquivo — so no objeto em memoria.

    Recalcula SEMPRE, inclusive com `pronuncias` vazio: tirar uma palavra da
    lista tem que desfazer a troca, e "vazio" e o caso em que isso acontece.
    """
    for cap in doc.chapters:
        for bloco in cap.blocks:
            # `Sentence` e frozen: troca a lista, nao o campo. E frozen de
            # proposito — `ord` e endereco no cache de audio e nao pode mudar
            # debaixo de ninguem —, entao `replace` preserva todo o resto.
            bloco.sentences[:] = [
                replace(
                    frase,
                    speech=normalize.normalizar(
                        frase.text, lang=frase.lang, pronuncias=pronuncias
                    ),
                )
                for frase in bloco.sentences
            ]


def limpar_antigos(*, raiz: Path | None = None) -> int:
    """Apaga cache de versoes anteriores do parser. Devolve quantos foram.

    Nao mexe na versao atual, e por isso nunca destroi texto de OCR vivo — o
    arquivo da versao corrente continua la. Ver o aviso no topo do modulo.
    """
    base = raiz or dir_cache_parse()
    sufixo_atual = f".{PARSER_VERSAO}{SUFIXO}"
    apagados = 0
    for arquivo in base.glob(f"*{SUFIXO}"):
        if arquivo.name.endswith(sufixo_atual):
            continue
        try:
            arquivo.unlink()
            apagados += 1
        except OSError as erro:  # noqa: PERF203
            log.debug("nao apagou %s: %s", arquivo.name, erro)
    return apagados


# --------------------------------------------------------------------------- #
#  Serializacao
# --------------------------------------------------------------------------- #
# Feita a mao, e nao com `dataclasses.asdict`, por dois motivos: as chaves
# curtas ("o", "t", "s") cortam ~40% do JSON de um livro grande, e um formato
# explicito nao muda sozinho quando alguem adiciona um campo — o que evita
# gravar cache que a versao anterior nao le sem que o `parser_version` mude.
def para_dict(doc: Document, *, e_de_ocr: bool = False) -> dict:
    return {
        "book_id": doc.book_id,
        "titulo": doc.title,
        "autor": doc.author,
        "idioma": doc.lang_prior,
        "parser": doc.parser_version,
        "ocr": e_de_ocr,
        "glifos": GLIFOS,
        "diag": doc.diagnostico,
        "caps": [
            {
                "i": c.idx,
                "t": c.title,
                "b": [
                    {
                        "i": b.idx,
                        "k": b.kind,
                        "t": b.text,
                        "p": b.pagina,
                        "s": [[s.ord, s.text, s.speech, s.lang, s.char_start] for s in b.sentences],
                    }
                    for b in c.blocks
                ],
            }
            for c in doc.chapters
        ],
    }


def de_dict(dados: dict) -> Document:
    capitulos = [
        Chapter(
            idx=int(c.get("i", i)),
            title=str(c.get("t", "")),
            blocks=[
                Block(
                    idx=int(b.get("i", 0)),
                    kind=b.get("k", "para"),
                    text=str(b.get("t", "")),
                    pagina=int(b.get("p", 0)),
                    sentences=[
                        Sentence(ord=int(s[0]), text=s[1], speech=s[2], lang=s[3],
                                 char_start=int(s[4]))
                        for s in b.get("s", ())
                    ],
                )
                for b in c.get("b", ())
            ],
        )
        for i, c in enumerate(dados.get("caps", ()))
    ]
    return Document(
        book_id=str(dados.get("book_id", "")),
        title=str(dados.get("titulo", "")),
        author=str(dados.get("autor", "")),
        lang_prior=str(dados.get("idioma", "pt")),
        chapters=capitulos,
        parser_version=int(dados.get("parser", PARSER_VERSAO)),
        diagnostico=dict(dados.get("diag", {})),
    )
