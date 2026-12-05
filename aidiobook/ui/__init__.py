"""UI — FastAPI + WebSocket + JS vanilla numa janela `pywebview`, em 127.0.0.1.

Molde: `LucyChan/lucy/ui/{events,server,runtime}.py` + `lucy/ui/web/`. Sem npm,
sem build step. Herda o fallback gracioso da Lucy: pywebview falhando -> abre no
navegador na mesma URL.

`asyncio` fica **confinado aqui**. O resto do projeto e threads + Event + RLock.

Cinco telas: Biblioteca, Leitor, Ajustes, **Desempenho** e Exportar. A tela de
Desempenho existe porque "nao pode pesar" e a restricao que mais importa pro
usuario: espelha `performance.yaml` 1:1 em controles nomeados e tem um medidor
ao vivo do que **o proprio app** consome (psutil no processo, nao no sistema).
E isso que transforma "confia, e leve" num numero que ele ve.

Acessibilidade e requisito, nao extra — o usuario final e um familiar, nao um
dev: `--fs-base` em rem governando toda a UI, alto contraste, alvos >= 44 px,
atalhos de teclado e teclas de midia.
"""
