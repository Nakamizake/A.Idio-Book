"""Confere o que entrou no EXE — lendo o pacote, nao a pasta.

## Por que isto existe como script

Eu tentei conferir isto com `Test-Path _internal\\httpx`. Essa conferencia e
INVALIDA: modulo Python puro mora dentro do arquivo compactado embutido no
proprio `.exe`, nao como pasta em disco. O teste daria "nao tem httpx" com o
httpx dentro, e daria "nao tem h11" com o h11 dentro — ou seja, responderia
"limpo" sempre, sobre qualquer pacote. Foi a licao 105(b) de novo, a
verificacao que nao verifica: confira na camada onde a coisa de fato esta.

Pasta em disco so serve pra arquivo de DADOS (o `certifi/cacert.pem`, por
exemplo). Codigo esta no `PYZ`, que esta dentro do `CArchive` do executavel.

## O que ele responde

Os `httpx`/`httpcore`/`certifi` tem que dar **0** (restricao nº 1: o app nao
fala com a internet e nao deve nem carregar como sair). O `h11` e o `bottle`
tem que dar **diferente de zero**: o `httptools` nao esta instalado, entao o
uvicorn usa o `h11` pra servir a UI em 127.0.0.1, e o `webview/__init__.py`
avalia `http.BottleServer` como valor padrao de argumento. Cortar esses dois
quebraria o app **so no exe**. `httpx` fala com a internet; `h11` e `bottle`
falam com o localhost.

Uso:
    .venv/Scripts/python.exe scripts/ver_pacote.py
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader

RAIZ = Path(__file__).resolve().parent.parent
EXE_PADRAO = RAIZ / "build" / "dist" / "A.Idio Book" / "A.Idio Book.exe"

# Tem que dar zero: cliente HTTP de saida e a lista de CAs que ele usaria.
PROIBIDOS = ("httpx", "httpcore", "certifi")
# Tem que dar diferente de zero: estes servem o localhost.
OBRIGATORIOS = ("h11", "bottle")
# Sem este modulo o uvicorn nao tem com que falar HTTP/1.1.
CHAVE = "uvicorn.protocols.http.h11_impl"


def modulos_do_exe(exe: Path) -> list[str]:
    """Os nomes de modulo embutidos no executavel."""
    carq = CArchiveReader(str(exe))
    nome_pyz = next(n for n in carq.toc if str(n).endswith(".pyz"))
    with tempfile.TemporaryDirectory() as tmp:
        alvo = Path(tmp) / "extraido.pyz"
        alvo.write_bytes(carq.extract(nome_pyz))
        return list(ZlibArchiveReader(str(alvo)).toc)


def contar(nomes: list[str], pacote: str) -> int:
    return sum(1 for n in nomes if n == pacote or n.startswith(pacote + "."))


def main() -> int:
    exe = Path(sys.argv[1]) if len(sys.argv) > 1 else EXE_PADRAO
    if not exe.exists():
        print(f"nao achei o exe: {exe}")
        print("rode o build primeiro: powershell -File scripts/build.ps1")
        return 2

    nomes = modulos_do_exe(exe)
    print(f"{exe.name}: {len(nomes)} modulos Python embutidos")
    problemas: list[str] = []

    for pacote in PROIBIDOS:
        q = contar(nomes, pacote)
        print(f"  {pacote:10} {q:4} modulos   (tem que ser 0)")
        if q:
            problemas.append(f"{pacote} voltou ao pacote ({q} modulos)")

    for pacote in OBRIGATORIOS:
        q = contar(nomes, pacote)
        print(f"  {pacote:10} {q:4} modulos   (tem que ser > 0)")
        if not q:
            problemas.append(f"{pacote} saiu do pacote — isso quebra o app SO no exe")

    tem = CHAVE in nomes
    print(f"  {CHAVE}: {'presente' if tem else 'FALTANDO'}")
    if not tem:
        problemas.append(f"{CHAVE} faltando — o servidor da UI nao sobe")

    # Dado em disco: aqui a pasta e a camada certa.
    cacert = exe.parent / "_internal" / "certifi"
    print(f"  _internal/certifi/ em disco: {'EXISTE' if cacert.exists() else 'nao existe'}")
    if cacert.exists():
        problemas.append("_internal/certifi/ voltou ao disco")

    print()
    if problemas:
        for p in problemas:
            print(f"!! {p}")
        return 1
    print("pacote limpo: sem cliente HTTP, com o que serve o localhost.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
