"""O app nao fala com a internet — e o pacote nao deve nem SABER como.

## O defeito que isto conserta (auditoria de 2026-10-02)

O `requirements.txt` afirmava, com todas as letras, que o `httpx` era "so pro
`TestClient` do FastAPI" e que "nada disto entra no instalador do M9". Entrava:
**65 modulos** de `httpx`/`httpcore` no pacote entregue, mais o `cacert.pem` do
`certifi` em disco.

O caminho, tracado no xref: `kokoro-onnx` -> `phonemizer-fork` -> `segments` ->
`csvw` -> `rdflib` -> `rdflib/contrib/rdf4j/client.py`, que tem `import httpx`
no topo. E o detalhe que decide: no `rdflib` o `httpx` e **extra**
(`extra == "rdf4j"`), e o `rdflib/__init__.py` nao importa `contrib`. Ou seja,
aquilo viajava **so porque eu instalo o httpx pra rodar os testes** — o
PyInstaller varre submodulos e resolve o import opcional porque o pacote estava
na maquina por acaso. E a licao 92 outra vez (o artefato herdando o ambiente de
quem compila), agora numa variavel diferente.

## Por que isso e seguranca, e nao arrumacao

A restricao nº 1 e "100% offline". O app nao fazia requisicao nenhuma — isso era
verdade. Mas a **capacidade** ia embarcada: qualquer coisa que consiga execucao
dentro do processo (um `.onnx` adulterado, um release comprometido de qualquer
um dos ~60 pacotes transitivos, um defeito de memoria no parser de PDF) achava
ali um cliente TLS com proxy, SOCKS e lista de autoridades certificadoras ja
pronta, sem precisar baixar nada. Tirar isso nao impede a execucao: tira o
canal de saida dela.

## O que NAO pode entrar nesta lista

**`h11` fica.** O `httptools` nao esta instalado, entao o `uvicorn` cai no
`h11` pra falar HTTP/1.1 — e e ele que serve a UI em `127.0.0.1`. Excluir o
`h11` mataria o servidor, e **so no exe**, que e a pior categoria de defeito
deste projeto. A auditoria sugeriu excluir, eu conferi o `uvicorn/config.py` e
o TOC (`uvicorn.protocols.http.h11_impl` esta no pacote) e nao excluo.

**`bottle` fica.** O `webview/http.py` faz `import bottle` no topo, e o
`webview/__init__.py` avalia `http.BottleServer` como **valor padrao de
argumento** — ou seja, no import. Sem `bottle` a janela nao abre, mesmo que o
servidor do pywebview nunca seja usado.

A diferenca entre os dois grupos e simples: `httpx` fala com a internet,
`h11` e `bottle` falam com o localhost.
"""

from __future__ import annotations

# Cliente HTTP de saida e a lista de CAs que ele usaria. Nenhum destes tem
# funcao no app: ver o cabecalho pra quem os arrastava.
PROIBIDOS = ("httpx", "httpcore", "certifi")


def _raiz(nome: str) -> str:
    return nome.split(".", 1)[0]


def conferir(puros: list, binarios: list | None = None) -> list[str]:
    """Os modulos proibidos encontrados no pacote. Vazio = limpo.

    Recebe o TOC do PyInstaller (`a.pure`), onde cada entrada e uma tupla cujo
    primeiro item e o nome do modulo.
    """
    nomes = {_raiz(str(entrada[0])) for entrada in puros}
    nomes |= {_raiz(str(entrada[0])) for entrada in (binarios or ())}
    return sorted(n for n in nomes if n in PROIBIDOS)


def exigir_pacote_sem_rede(puros: list, binarios: list | None = None) -> None:
    """Derruba o build se um cliente HTTP voltar ao pacote.

    Falhar aqui e o unico jeito honesto: a presenca do `httpx` nao muda **nada**
    no comportamento do app, entao nenhum teste de funcionalidade pegaria a
    volta dele. Foi assim que ele ficou no pacote por um marco inteiro, com um
    comentario meu dizendo o contrario.
    """
    achados = conferir(puros, binarios)
    if achados:
        raise SystemExit(
            "o pacote ficou com cliente HTTP dentro: "
            + ", ".join(achados)
            + ". O app e offline (restricao nº 1) e nao deve carregar como sair. "
            "Normalmente isso volta porque uma dependencia de DESENVOLVIMENTO "
            "entrou no venv e o PyInstaller resolveu um import opcional (foi o "
            "caso do `rdflib.contrib` via httpx dos testes). Veja os `excludes` "
            "do aidiobook.spec e scripts/nada_de_rede.py."
        )
