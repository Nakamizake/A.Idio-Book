"""Entrypoint do A.Idio Book.

Fino de proposito: toda a logica de linha de comando vive em `aidiobook.cli`,
que usa `argparse` (nao leitura crua de `sys.argv`). Assim o mesmo codigo serve
pro `python main.py ...` em dev e pro executavel do PyInstaller no M9.
"""

from __future__ import annotations

import os
import sys


def _dar_saida_a_quem_nao_tem() -> None:
    """No exe de JANELA, `sys.stdout` e `sys.stderr` sao `None`. Isso quebra.

    E o modo `console=False` do PyInstaller: nao ha console, e o Python poe
    `None` nos dois. O `print` embutido aguenta (o CPython devolve em silencio
    quando nao ha para onde escrever), mas **biblioteca de terceiro nao**, e
    nenhuma delas avisa. Dois casos ja medidos neste projeto, os dois no
    primeiro build do M9:

    - o `uvicorn` chama `sys.stdout.isatty()` ao montar o formatter dele;
    - o `rich`, que a CLI usa, pergunta a mesma coisa ao criar o `Console`.

    Auditar cada dependencia a procura de quem toca em `stdout` nao escala —
    e a proxima versao de qualquer uma delas pode passar a tocar. Dar a elas
    um arquivo de verdade (o buraco negro do sistema) resolve a classe toda,
    em quatro linhas, no ponto mais cedo possivel do processo.

    O log em disco nao depende disto: quem escreve nele e o
    `RotatingFileHandler` do `logging_setup`, que nunca passou por aqui.
    """
    if not getattr(sys, "frozen", False):
        return
    for nome in ("stdout", "stderr"):
        if getattr(sys, nome, None) is None:
            setattr(sys, nome, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115


_dar_saida_a_quem_nao_tem()

from aidiobook.cli import main  # noqa: E402 - precisa vir depois do conserto acima

if __name__ == "__main__":
    sys.exit(main())
