"""Abrir uma pasta nossa no gerenciador de arquivos do sistema.

E o unico lugar do projeto que pede pro SO fazer alguma coisa fora do processo.
Duas travas, e nenhuma das duas e paranoia decorativa:

1. **So pasta nossa.** O caminho tem que estar dentro de `dados_usuario()`.
   Quem chama vem da UI, e a UI vem de HTTP; sem esta checagem o botao "abrir a
   pasta" seria "abra qualquer diretorio da maquina dele" — o mesmo erro que o
   endpoint de MP3 evita montando o caminho em vez de recebe-lo.

2. **Sem `shell=True`, sempre lista de argumentos.** Nome de pasta com espaco e
   a regra aqui (`A.Idio Book`), e concatenar isso numa string de shell e como
   se aprende a errar.

Restricao no. 5: o codigo e OS-agnostico. `os.startfile` so existe no Windows,
entao os outros dois ramos existem pra o app rodar do fonte no Linux/macOS sem
`AttributeError` — nao porque haja instalador pra eles.
"""

from __future__ import annotations

import logging
import subprocess
import sys
from pathlib import Path

from aidiobook.paths import dados_usuario

log = logging.getLogger(__name__)


def _e_nossa(caminho: Path) -> bool:
    try:
        caminho.resolve().relative_to(dados_usuario().resolve())
    except (OSError, ValueError):
        return False
    return True


def abrir_pasta(caminho: Path) -> bool:
    """Abre a pasta no Explorer/Finder/gerenciador. True se deu pra pedir.

    Cria a pasta se ela nao existir: as nossas nascem sob demanda, e "guardados
    para ouvir depois" e exatamente a que ainda nao existe antes do primeiro
    uso — o botao abrir nada seria pior do que abrir uma pasta vazia.
    """
    if not _e_nossa(caminho):
        log.warning("abrir_pasta recusado (fora dos dados do app): %s", caminho)
        return False

    try:
        caminho.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            import os

            os.startfile(caminho)  # noqa: S606 - caminho nosso, validado acima
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(caminho)])  # noqa: S603,S607
        else:
            subprocess.Popen(["xdg-open", str(caminho)])  # noqa: S603,S607
    except (OSError, ValueError) as exc:
        # Sem gerenciador de arquivos (servidor sem GUI) nao e erro do app: a
        # tela mostra o caminho escrito do lado, que continua copiavel.
        log.warning("nao consegui abrir %s: %s", caminho, exc)
        return False
    return True
