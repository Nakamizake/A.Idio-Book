"""TXT -> `Document`. O caso facil, com uma armadilha so: encoding.

Sao 6 arquivos no acervo dele, mas o leitor vale por outro motivo: e o unico
formato em que da pra escrever um `Document` a mao num teste, e e o destino
natural do texto que sair do OCR (M8).

## A armadilha

`.txt` de acervo brasileiro quase nunca e UTF-8: e cp1252 ou latin-1, salvo por
um editor de vinte anos atras. Ler como UTF-8 com `errors="replace"` "funciona"
e enche o livro de U+FFFD; ler como latin-1 nunca falha mas transforma UTF-8
legitimo em "Ã§Ã£o". Por isso a ordem e: tenta UTF-8 estrito, e so cai pro
cp1252 se ele levantar — que e exatamente o sinal de que nao era UTF-8.

Note que o `classifier` faz o contrario (UTF-8 com `replace`), e esta certo la:
ele so conta caracteres pra decidir a classe, e nao guarda o texto. Aqui o texto
E o produto.
"""

from __future__ import annotations

import logging
from pathlib import Path

from aidiobook.ingest import cleaner, montagem
from aidiobook.ingest.base import Block, Document

log = logging.getLogger(__name__)

EXTENSOES = (".txt",)

# Ordem de tentativa. cp1252 e superset do latin-1 e cobre aspas curvas do
# Word, que e a origem mais comum desses arquivos.
ENCODINGS = ("utf-8", "cp1252", "latin-1")


class TxtReader:
    """Leitor de texto puro. Ver `base.DocumentReader`."""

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
        from aidiobook.library import metadata

        texto, encoding = ler_texto(caminho)
        blocos = blocos_de_texto(texto)
        diag = {"encoding_" + encoding: 1, "blocos": len(blocos)}
        return montagem.montar(
            blocos,
            book_id=book_id,
            titulo=metadata.titulo_de_arquivo(caminho),
            pronuncias=pronuncias,
            diagnostico=diag,
        )


def ler_texto(caminho: Path) -> tuple[str, str]:
    """`(texto, encoding usado)`. Ver a armadilha no docstring do modulo."""
    dados = caminho.read_bytes()
    for encoding in ENCODINGS:
        try:
            return dados.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    # latin-1 nunca chega aqui (decodifica qualquer byte), mas o fallback fica
    # explicito pra que uma mudanca em ENCODINGS nao vire um crash silencioso.
    return dados.decode("latin-1", errors="replace"), "latin-1"


def blocos_de_texto(texto: str) -> list[Block]:
    """Texto corrido -> blocos, separando por linha em branco.

    Sem geometria nao ha refluxo possivel, entao a convencao do formato e a
    unica pista: linha em branco separa paragrafo. Um `.txt` sem linha em branco
    nenhuma vira um bloco gigante — e o `segmenter` ainda o quebra em frases,
    entao a narracao funciona; so as pausas de paragrafo se perdem.
    """
    bruto = cleaner.normalizar_unicode(texto.replace("\r\n", "\n").replace("\r", "\n"))
    blocos: list[Block] = []
    for pedaco in bruto.split("\n\n"):
        # Dentro do paragrafo, quebra de linha e so largura de tela: vira espaco.
        conteudo = " ".join(linha.strip() for linha in pedaco.split("\n")).strip()
        if not conteudo:
            continue
        kind = cleaner.classificar_bloco(conteudo, tamanho=0.0, tamanho_corpo=0.0)
        blocos.append(Block(idx=len(blocos), kind=kind, text=conteudo))
    return blocos
