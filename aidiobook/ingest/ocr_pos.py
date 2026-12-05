"""O pouco que da pra consertar em texto de OCR **sem um dicionario**.

Este modulo e deliberadamente pequeno, e o tamanho dele e a decisao.

## O que o PLANO pedia, e por que metade disso nao esta aqui

O §OCR listava `rn`->`m`, `1`<->`l`<->`I`, `0`<->`O` e acento perdido. Todas
essas trocas sao **ambiguas em portugues**, e aplicadas as cegas trocam um erro
por outro:

- `rn`->`m` transforma **carne** em "came", **perna** em "pema", **forno** em
  "fomo". Sao palavras comuns em prosa; o par que a regra conserta e mais raro
  que o par que ela quebra.
- `1`->`l` transforma **1975** em "l975", e livro tem data em toda pagina.
- `0`->`O` transforma **2010** em "2O1O".

O que torna essas regras seguras e a pergunta *"a palavra resultante existe em
portugues e a original nao?"* — ou seja, **um dicionario**, que e exatamente o
que o PLANO tambem pedia e que ainda nao esta medido. Sem ele, a versao honesta
e nenhuma troca de caractere. Isto e a licao 5 do CLAUDE.md aplicada antes do
erro: heuristica calibrada no palpite parece conserto e nao e.

## O que sobra, e por que estas sao seguras

Ruido que **nao e palavra nenhuma** — a sujeira da borda da pagina, a marca de
grampo, o risco da lombada. O motor devolve isso como um token de um ou dois
caracteres sem letra e sem digito, e nada em portugues se parece com isso a
nao ser pontuacao de verdade, que a lista `_PONTUACAO_DE_VERDADE` preserva.
Apagar um traco solto nao pode inventar palavra; trocar `rn` por `m` pode.
"""

from __future__ import annotations

import re

# Pontuacao que aparece sozinha em texto legitimo: travessao de fala (constante
# em romance PT), reticencias, e o hifen de linha que o `cleaner` ainda vai
# tratar. Tudo isto SOBREVIVE.
_PONTUACAO_DE_VERDADE = {"-", "–", "—", "...", "…", "*", "§"}

# Sem letra e sem digito em lugar nenhum.
_SEM_CONTEUDO = re.compile(r"^[^\w]+$", re.UNICODE)

_ESPACOS = re.compile(r"[ \t ]+")


def _e_ruido(token: str) -> bool:
    if token in _PONTUACAO_DE_VERDADE:
        return False
    # Tres caracteres ja e pontuacao composta plausivel (`?!`, `],`, `).`).
    return len(token) <= 2 and bool(_SEM_CONTEUDO.match(token))


def arrumar(texto: str) -> str:
    """Tira o ruido de digitalizacao de UMA linha reconhecida.

    Nao mexe em palavra: ver o cabecalho do modulo para o motivo de nao haver
    troca de caractere aqui.
    """
    tokens = [t for t in _ESPACOS.split(texto.strip()) if t]
    limpos = [t for t in tokens if not _e_ruido(t)]
    return " ".join(limpos)
