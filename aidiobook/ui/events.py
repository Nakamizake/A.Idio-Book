"""Barramento de eventos: quem PRODUZ nao sabe quem OUVE.

Molde de `lucy/ui/events.py`, com duas diferencas que vieram do que este projeto
e (e a Lucy nao era):

1. **Assinante quebrado e LOGADO, nao engolido.** A Lucy faz `except Exception:
   pass` aqui. A regra deste projeto (ver CLAUDE.md) e que falha nao derruba o
   app mas *fica registrada* — um assinante que morre em silencio vira "a UI
   parou de atualizar e ninguem sabe por que", que e exatamente o tipo de bug
   que so aparece na maquina dele.
2. **O evento mais quente e o do highlight**, e ele nasce na thread do feeder do
   player. Ou seja: o callback do assinante roda *na thread que alimenta o
   audio*. Um assinante lento aqui nao deixa a UI feia — ele fura o ring e vira
   underrun audivel. Dai a regra abaixo valer mais aqui do que valia la.

⚠️ **Os callbacks rodam na thread de quem publicou e nao podem bloquear.** O
assinante do WebSocket so empurra pra uma `asyncio.Queue` e volta na hora (ver
`ui/server.py`). Nada de I/O, nada de lock disputado, nada de `time.sleep`.

## Vocabulario

O `player/engine.py` ja tem a dataclass `Agora`, que o M5 escreveu como "retrato
do player num instante; tudo o que a UI precisa mostrar". Os eventos de player
carregam **exatamente** ela, serializada — se a UI precisar de um campo novo,
ele entra no `Agora` e chega aqui de graca, em vez de existir um segundo modelo
de "o que a tela mostra" que envelhece em paralelo.

| tipo | quando | campos |
|---|---|---|
| `livro` | outro livro foi aberto | `book_id`, `titulo`, `capitulos` |
| `agora` | mudou a frase, o estado ou a velocidade | os campos de `Agora` |
| `capitulo` | o player entrou noutro capitulo | `idx`, `titulo`, `humano` |
| `prerender` | o worker mudou de estado | `estado`, `capitulo`, `motivo` |
| `medidor` | ~1x por segundo, so com a tela Desempenho aberta | `cpu`, `ram_mb`, `rtf`, `nucleos` |
| `biblioteca` | o scan andou ou terminou | `fase`, `feitos`, `total` |
| `render` | progresso de render de um capitulo | `book_id`, `capitulo`, `feitas`, `total` |
| `disco` | a poda ou uma limpeza liberou espaco | os campos de `Runtime.disco()` |
| `guardados` | ele guardou ou apagou um MP3 | os campos de `Runtime.guardados()` |
| `aviso` / `erro` | qualquer modulo | `msg` |

`aviso`/`erro` existem porque a UI e a primeira coisa neste projeto que pode
*mostrar* um problema pro usuario. Ate aqui uma falha graciosa ia pro log e
ninguem lia. Um livro que nao abre tem que virar texto na tela, nao uma capa que
some sem explicacao.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

log = logging.getLogger(__name__)

Evento = dict[str, Any]
Assinante = Callable[[Evento], None]


class EventBus:
    """Pub/sub sincrono e thread-safe. Sem fila, sem thread propria.

    Sem fila de proposito: a fila mora em quem consome (a `asyncio.Queue` por
    conexao WebSocket), porque so o consumidor sabe o que fazer quando ela
    enche. Para o highlight a resposta certa e *descartar o mais antigo* — uma
    frase atrasada nao interessa a ninguem —, e essa decisao nao cabe aqui.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._assinantes: list[Assinante] = []

    def inscrever(self, cb: Assinante) -> Callable[[], None]:
        """Registra um assinante. Devolve a funcao que cancela a inscricao."""
        with self._lock:
            self._assinantes.append(cb)

        def cancelar() -> None:
            with self._lock:
                if cb in self._assinantes:
                    self._assinantes.remove(cb)

        return cancelar

    def publicar(self, tipo: str, **dados: Any) -> None:
        evento: Evento = {"tipo": tipo, "ts": time.time(), **dados}
        # A copia sob lock existe porque um assinante pode se cancelar de dentro
        # do proprio callback (a conexao WS cai no meio do envio) — iterar a
        # lista viva daria RuntimeError na thread do feeder.
        with self._lock:
            assinantes = list(self._assinantes)
        for cb in assinantes:
            try:
                cb(evento)
            except Exception:  # noqa: BLE001 - um assinante quebrado nao derruba o resto
                log.exception("assinante do EventBus falhou no evento %r", tipo)

    @property
    def n_assinantes(self) -> int:
        with self._lock:
            return len(self._assinantes)
