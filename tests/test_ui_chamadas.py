"""O JS chama a rota com o METODO que ela aceita?

## O defeito (2026-10-02, achado por ele na tela Exportar)

Trocar o limite de espaco respondia **405**. A causa: `App.api(caminho, corpo)`
decide o metodo pela **presenca do corpo** — sem corpo vira `GET`. A tela
chamava `App.api("/api/disco/podar")` sem corpo, e `/api/disco/podar` so existe
como `POST`. Um `POST` sem corpo e normal, e o ajudante tornava isso
inexprimivel: o jeito de pedir `POST` e mandar `{}`.

Nenhum teste pegava porque os dois lados estavam certos **isoladamente** — a
rota existe, o ajudante funciona. O que estava errado era a JUNCAO, que e a
licao 32 outra vez (o `<a href>` e o `<audio src>` que levavam 403: href certo,
endpoint certo, clique errado).

Este teste le as duas pontas do repositorio e cruza. Nao substitui exercitar a
UI, mas pega a familia inteira de uma vez, nas ~30 rotas, inclusive nas telas
que ninguem abriu hoje.
"""

from __future__ import annotations

import re
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
SERVIDOR = RAIZ / "aidiobook" / "ui" / "server.py"
WEB = RAIZ / "aidiobook" / "ui" / "web"

# `@app.get("/api/x")` / `@app.post("/api/x")`
ROTA = re.compile(r"""@app\.(get|post)\(\s*["']([^"']+)["']""")
# `App.api("/api/x")` -> sem corpo (GET) · `App.api("/api/x", algo)` -> POST
CHAMADA = re.compile(r"""App\.api\(\s*["']([^"']+)["']\s*(,)?""")


def _rotas() -> dict[str, set[str]]:
    """Caminho -> metodos que o servidor aceita."""
    metodos: dict[str, set[str]] = {}
    for verbo, caminho in ROTA.findall(SERVIDOR.read_text(encoding="utf-8")):
        metodos.setdefault(caminho, set()).add(verbo.upper())
    return metodos


def _chamadas() -> list[tuple[Path, str, str]]:
    """(arquivo, caminho, metodo que o `App.api` vai usar de fato)."""
    achadas = []
    for js in WEB.rglob("*.js"):
        for caminho, virgula in CHAMADA.findall(js.read_text(encoding="utf-8")):
            achadas.append((js, caminho, "POST" if virgula else "GET"))
    return achadas


def test_toda_chamada_do_JS_usa_um_metodo_que_a_ROTA_aceita():
    """O 405 da tela Exportar, prendido pela forma e nao pelo caso.

    `App.api(x)` sem corpo sai como GET. Se `x` so existe como POST, o clique
    morre com 405 — e so quem abrir aquela tela descobre.
    """
    rotas = _rotas()
    assert rotas, "nao li rota nenhuma do server.py — o padrao mudou?"

    erros = []
    for js, caminho, metodo in _chamadas():
        # Rota com parametro (`/api/capitulo/{idx}`) e montada por concatenacao
        # no JS; so conferimos as literais que casam exatamente.
        if caminho not in rotas:
            continue
        if metodo not in rotas[caminho]:
            aceita = "/".join(sorted(rotas[caminho]))
            erros.append(
                f"{js.name}: App.api(\"{caminho}\") sai como {metodo}, "
                f"mas a rota aceita {aceita}. "
                f"Para POST sem corpo, passe um objeto vazio: App.api(\"{caminho}\", {{}})"
            )

    assert not erros, "chamada do JS com o metodo errado:\n  " + "\n  ".join(erros)


def test_o_cruzamento_realmente_olha_alguma_coisa():
    """Contrapeso: um teste que nao acha nada passa verde pra sempre.

    Se o regex de rota ou o de chamada parar de casar (renomear `App.api`,
    trocar o decorador), o teste de cima vira enfeite silencioso. Este exige
    que as duas pontas tenham sido lidas de verdade.
    """
    rotas = _rotas()
    chamadas = _chamadas()
    assert len(rotas) >= 20, f"li so {len(rotas)} rotas do server.py"
    assert len(chamadas) >= 10, f"li so {len(chamadas)} chamadas no JS"
    assert any(c == "/api/disco/podar" for _, c, _ in chamadas), (
        "a chamada que originou este teste sumiu do JS"
    )
