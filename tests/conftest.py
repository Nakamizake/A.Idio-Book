"""Rede de protecao da suite inteira: nenhum teste escreve nos dados de verdade.

Antes de 2026-09-27 cada arquivo de teste se defendia sozinho, redirecionando
`LOCALAPPDATA`/`XDG_DATA_HOME` numa fixture propria — e quem esquecesse
escrevia no perfil de quem roda a suite. Com o modo portatil (os dados passaram
a morar ao lado do programa, ver `paths.py`), esquecer ficou mais caro: um
`portatil.txt` na raiz do repo faria a suite despejar PCM, catalogo e log
**dentro do proprio projeto**.

`AIDIOBOOK_DADOS` vence as duas decisoes — modo portatil e perfil — entao uma
linha aqui fecha as duas portas de uma vez, para todo teste, inclusive os que
ainda nem existem.
"""

from __future__ import annotations

import pytest

from aidiobook import paths


@pytest.fixture(autouse=True)
def dados_fora_do_mundo(tmp_path, monkeypatch):
    monkeypatch.setenv(paths.ENV_DADOS, str(tmp_path / "dados"))
    # A sondagem de escrita e lembrada por caminho; `tmp_path` e novo a cada
    # teste, mas limpar aqui evita que um teste que finge disco cheio deixe a
    # resposta dele para o proximo.
    paths._ESCREVIVEL.clear()
    yield
    paths._ESCREVIVEL.clear()
