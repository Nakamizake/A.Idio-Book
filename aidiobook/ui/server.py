"""O servidor local: FastAPI + WebSocket, em 127.0.0.1 e so.

Esta e a primeira vez no projeto que o app abre um socket. Vale escrever o que
isso significa e o que NAO significa, porque a restricao no. 1 ("100% offline")
continua valendo inteira: nada aqui fala com a internet. O socket e um *loopback*
— o navegador e o servidor sao o mesmo processo, na mesma maquina, e o pacote
nunca chega na placa de rede. O Windows ainda vai perguntar sobre o firewall na
primeira execucao (ele pergunta de qualquer listen); pode negar acesso publico
que o app funciona igual.

## As tres travas, e por que cada uma existe

O que muda com uma porta aberta e que **qualquer pagina web que ele visitar no
navegador dele pode tentar falar com esta porta**. Nao e paranoia distante: e o
ataque padrao contra app-que-serve-localhost (CSRF de origem cruzada). As tres
travas abaixo fecham isso, e nenhuma delas custa nada pra ele:

1. **Escuta so em 127.0.0.1.** Nenhuma outra maquina da rede alcanca — nem o PC
   de onde vem a pasta de livros compartilhada.
2. **Token por execucao** (`secrets.token_urlsafe`), exigido em todo `/api/*` e
   no `/ws`. A pagina recebe o token na URL que o proprio app abre; um site de
   terceiro pode *disparar* um POST pra ca, mas nao pode **ler** a resposta
   (o navegador barra sem CORS, e nos nao mandamos CORS nenhum) — entao nao tem
   como descobrir o token. Sem token, o comando morre no middleware.
3. **Conferencia do `Host`.** Fecha DNS rebinding, que e o truque que contorna
   a trava 1: um dominio que resolve pra 127.0.0.1 e ai passa a ser
   "mesma origem" aos olhos do navegador. O `Host` dele nao seria `127.0.0.1`.

## Nao existe endpoint que abre um caminho arbitrario

`Runtime.abrir_arquivo()` aceita qualquer `Path` — e util na CLI, onde quem
chama e ele mesmo no terminal. Aqui ele **nao e exposto**. So `/api/abrir` com
um `book_id`, que tem que estar no catalogo pra virar caminho. Publicar o outro
transformaria a porta local num "leia/toque qualquer arquivo do disco", que e
exatamente o primitivo que um CSRF procura (ver item 23 do CLAUDE.md).

## Sync ou async: os endpoints sao `def`, de proposito

O `Runtime` e sincrono (threads + RLock) e algumas chamadas dele demoram —
`abrir()` faz ingest de um PDF de 400 paginas. Endpoint declarado `def` (e nao
`async def`) e rodado pelo FastAPI num threadpool, entao a chamada lenta nao
trava o event loop e a UI continua recebendo evento pelo WebSocket enquanto o
livro abre. O `asyncio` fica confinado no `/ws` e no `Servidor`.

## A ponte sync -> async

O `EventBus` publica na thread do vigia do runtime. Cada conexao WebSocket
captura o loop e empurra o evento numa `asyncio.Queue` via
`call_soon_threadsafe` — o callback do bus nunca bloqueia (ver o aviso em
`ui/events.py`). Fila cheia **descarta o mais antigo**: o evento mais quente e o
highlight, e um highlight atrasado nao interessa a ninguem. Bloquear o produtor
seria pior — ele e vizinho da thread que alimenta o audio.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import socket
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

if TYPE_CHECKING:
    from aidiobook.ui.runtime import Runtime

log = logging.getLogger(__name__)

WEB_DIR = Path(__file__).parent / "web"
HOST_PADRAO = "127.0.0.1"

# ~2 min de eventos represados (highlight a 4 Hz + medidor a 1 Hz). Generoso pra
# um congelamento momentaneo da aba, curto o bastante pra nao guardar historia
# que ninguem vai olhar.
MAX_FILA = 512

CABECALHO_TOKEN = "x-aidio-token"

# Os unicos `Host` que uma pagina legitima manda pra ca. Ver trava 3 no topo.
HOSTS_OK = frozenset({"127.0.0.1", "localhost", "[::1]", "::1"})

# Caminhos que dispensam token: e so casca estatica, sem dado nenhum do acervo.
# A pagina le o token da propria URL e o usa nas chamadas de API.
#
# ⚠️ Dois conjuntos, e a separacao NAO e estetica. Com um unico
# `path.startswith(LIVRES)` e `"/"` na lista, **todo** caminho passa livre — a
# trava do token vira decoracao e `/api/biblioteca` responde o acervo inteiro pra
# quem bater na porta. Foi assim que este arquivo nasceu; quem pegou foi o smoke
# test que bate no socket de verdade, nao o teste de unidade.
LIVRES_EXATOS = frozenset({"/", "/index.html", "/favicon.ico"})
LIVRES_PREFIXO = ("/static/",)


def _host_ok(cabecalho: str | None) -> bool:
    """O `Host` e um dos que uma pagina legitima mandaria pra 127.0.0.1?

    Separado do middleware porque o `/ws` precisa da MESMA regra: o
    `BaseHTTPMiddleware` do Starlette so ve escopo `http`, entao o handshake
    do WebSocket nunca passava por aqui e a defesa anti-DNS-rebinding nao
    valia pro socket. Regra em dois lugares diverge; funcao em dois lugares,
    nao.
    """
    anfitriao = (cabecalho or "").rsplit(":", 1)[0]
    return not anfitriao or anfitriao in HOSTS_OK


def criar_app(runtime: Runtime, *, token: str = "", controle: Any = None) -> FastAPI:
    """Monta o app. O token fica em `app.state.token` (o teste le dali).

    Sem caminho pra desligar a autenticacao de proposito: um parametro
    `auth=False` viraria, um dia, o default de alguem com pressa.
    """
    app = FastAPI(title="A.Idio Book", docs_url=None, redoc_url=None)
    app.state.token = token or secrets.token_urlsafe(16)
    app.state.runtime = runtime

    WEB_DIR.mkdir(parents=True, exist_ok=True)
    app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

    @app.middleware("http")
    async def guarda(request: Request, chamar: Any) -> Any:
        if not _host_ok(request.headers.get("host")):
            return JSONResponse({"erro": "host nao permitido"}, status_code=400)
        if not _livre(request.url.path) and not _token_ok(app, request):
            return JSONResponse({"erro": "token ausente ou invalido"}, status_code=403)

        resposta = await chamar(request)
        if _e_pagina(request.url.path):
            # `no-cache` NAO e "nao guarde": e "guarde, mas pergunte antes de
            # usar". Com o ETag que o StaticFiles ja manda, a pergunta e um 304
            # sobre localhost — custo nenhum.
            #
            # Sem isto o navegador serve a copia antiga por conta propria, e ai
            # o instalador do M9 troca os arquivos e ele continua vendo a versao
            # anterior do app ate limpar o cache — que e a ultima coisa que da
            # pra pedir por telefone pra quem nao e tecnico. Aconteceu aqui no
            # desenvolvimento: o `app.js` novo estava no servidor e a aba
            # continuou rodando o velho por varias recargas.
            resposta.headers["Cache-Control"] = "no-cache"
        return resposta

    # -- pagina ------------------------------------------------------------- #
    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(str(WEB_DIR / "index.html"))

    # -- biblioteca --------------------------------------------------------- #
    @app.get("/api/status")
    def status() -> dict:
        return runtime.status()

    @app.get("/api/biblioteca")
    def biblioteca(busca: str = "", todos: bool = False) -> dict:
        return runtime.biblioteca(busca=busca, todos=todos)

    @app.get("/api/continuar")
    def continuar() -> dict:
        return {"livros": runtime.continuar()}

    # -- livro -------------------------------------------------------------- #
    @app.post("/api/abrir")
    def abrir(payload: dict) -> dict:
        # So `book_id`: nada de caminho vindo de requisicao (ver o topo).
        velocidade = payload.get("velocidade")
        return runtime.abrir(
            str(payload.get("book_id", "")),
            voz=str(payload.get("voz", "")),
            velocidade=float(velocidade) if velocidade is not None else None,
        )

    @app.post("/api/fechar")
    def fechar() -> dict:
        runtime.fechar_livro()
        return {"ok": True}

    @app.get("/api/capitulos")
    def capitulos() -> dict:
        return runtime.capitulos()

    @app.get("/api/capitulo/{idx}")
    def capitulo(idx: int) -> dict:
        if idx < 0:
            raise HTTPException(status_code=404, detail="capitulo inexistente")
        return runtime.texto_do_capitulo(idx)

    @app.get("/api/retomar")
    def retomar() -> dict:
        return {"ord": runtime.retomar_de_onde_parou()}

    @app.get("/api/leitura")
    def leitura() -> dict:
        return runtime.leitura()

    @app.post("/api/recomecar")
    def recomecar() -> dict:
        # Sem corpo e sem `book_id`: so vale pro livro ABERTO, que e onde o botao
        # mora. Aceitar um id da requisicao abriria apagar o progresso de
        # qualquer livro por um POST.
        return runtime.recomecar_do_zero()

    @app.post("/api/lido")
    def lido(payload: dict) -> dict:
        # Tambem so o livro aberto (ver `/api/recomecar`). O formato do corpo
        # esta no docstring de `Runtime.marcar_lido`.
        return runtime.marcar_lido(payload)

    # -- controle ----------------------------------------------------------- #
    @app.post("/api/comando")
    def comando(payload: dict) -> dict:
        return runtime.comando(payload)

    @app.get("/api/medidor")
    def medidor() -> dict:
        return runtime.medidor()

    # -- ajustes ------------------------------------------------------------ #
    @app.get("/api/ajustes")
    def ajustes() -> dict:
        return runtime.ajustes()

    @app.post("/api/ajustes")
    def salvar_ajustes(payload: dict) -> dict:
        # O `runtime` recusa arquivo fora dos tres YAMLs conhecidos, entao um
        # `{"../../x.yaml": ...}` morre la — antes de virar caminho.
        return runtime.salvar_ajustes(payload)

    # -- janela ------------------------------------------------------------- #
    @app.post("/api/janela")
    def janela(payload: dict) -> dict:
        """A resposta da caixa do X: `sair` ou `continuar`.

        Sem janela nativa (modo navegador) `sair` derruba o servidor, que e o
        que mata o processo — fechar a aba nao para o audio, e nao deveria: a
        aba nao e o app.
        """
        acao = str(payload.get("acao", ""))
        if acao not in ("sair", "continuar"):
            raise HTTPException(status_code=422, detail="acao deve ser sair ou continuar")
        if controle is None:
            if acao == "sair":
                runtime.fechar()
            return {"ok": True, "janela": False}
        (controle.sair if acao == "sair" else controle.esconder)()
        return {"ok": True, "janela": True}

    @app.get("/api/exportaveis")
    def exportaveis() -> dict:
        return runtime.exportaveis()

    @app.get("/api/mp3/{book_id}/{idx}")
    def mp3(book_id: str, idx: int) -> FileResponse:
        """O MP3 de um capitulo. `book_id` e 64 hex, `idx` e inteiro.

        Nao pede livro aberto de proposito: o MP3 existe pra sobreviver ao
        sumico da fonte, e o HD dele vive desconectado. As travas continuam
        sendo forma, nao estado — `int` no tipo (o FastAPI recusa `../..` com
        422 antes de chegar aqui) e `book_id` conferido contra 64 hexadecimais
        no runtime, que MONTA o caminho a partir da raiz do cache em vez de
        receber um.
        """
        caminho = runtime.mp3_do_capitulo(book_id, idx)
        if caminho is None:
            raise HTTPException(status_code=404, detail="este capitulo ainda nao tem MP3")
        return FileResponse(str(caminho), media_type="audio/mpeg", filename=caminho.name)

    @app.get("/api/desempenho")
    def desempenho() -> dict:
        return runtime.desempenho()

    @app.post("/api/varrer")
    def varrer(payload: dict | None = None) -> dict:
        # Responde na hora; o andamento vai pelo evento `biblioteca` no
        # WebSocket. O scan real dele leva ~254 s sobre a rede — segurar a
        # resposta ate o fim so garantiria timeout no navegador.
        return runtime.varrer(incremental=bool((payload or {}).get("incremental", True)))

    @app.post("/api/pronuncias")
    def salvar_pronuncias(payload: dict) -> dict:
        itens = payload.get("itens")
        if not isinstance(itens, list):
            raise HTTPException(status_code=422, detail="esperado {'itens': [...]}")
        return runtime.salvar_pronuncias(itens)

    # -- preparar (M7) ------------------------------------------------------ #
    @app.post("/api/preparar")
    def preparar(payload: dict) -> dict:
        """Poe um livro na fila de preparo. Responde na hora.

        Nunca espera o preparo terminar: um livro de 10 h leva horas, e uma
        requisicao pendurada nisso so garante timeout no navegador. O que anda
        na tela e o evento `preparo` do WebSocket — mesmo desenho da varredura.
        """
        book_id = str((payload or {}).get("book_id", ""))
        if not book_id:
            raise HTTPException(status_code=422, detail="esperado {'book_id': ...}")
        return runtime.preparar(book_id, guardar=bool((payload or {}).get("guardar", False)))

    @app.post("/api/preparar/cancelar")
    def cancelar_preparo(payload: dict) -> dict:
        book_id = str((payload or {}).get("book_id", ""))
        if not book_id:
            raise HTTPException(status_code=422, detail="esperado {'book_id': ...}")
        return runtime.cancelar_preparo(book_id)

    @app.get("/api/preparar")
    def andamento_preparo() -> dict:
        """O estado da fila agora. A tela chama isto ao abrir; o resto vem por
        evento — sem isso, entrar na tela no meio de um preparo mostraria vazio
        ate o proximo aviso."""
        return runtime.andamento_preparo()

    # -- espaco em disco e guardados ---------------------------------------- #
    @app.get("/api/disco")
    def disco() -> dict:
        return runtime.disco()

    @app.post("/api/disco/limpar")
    def limpar(payload: dict) -> dict:
        """Esvazia UMA pasta descartavel. `chave`, nunca caminho.

        Quem decide o que e descartavel e `paths.MAPA`, no runtime. Aqui nao
        entra nem uma lista de nomes permitidos: duas listas em lugares
        diferentes e como se cria a que esta desatualizada.
        """
        return runtime.limpar(str(payload.get("chave", "")))

    @app.post("/api/disco/podar")
    def podar() -> dict:
        return runtime.podar_agora()

    @app.post("/api/abrir_pasta")
    def abrir_pasta(payload: dict) -> dict:
        return runtime.abrir_pasta(str(payload.get("chave", "")))

    @app.get("/api/guardados")
    def guardados() -> dict:
        return runtime.guardados()

    @app.post("/api/guardar")
    def guardar(payload: dict) -> dict:
        return runtime.guardar_capitulo(
            str(payload.get("book_id", "")), _inteiro(payload.get("idx"))
        )

    @app.post("/api/guardado/apagar")
    def apagar_guardado(payload: dict) -> dict:
        return runtime.apagar_guardado(
            str(payload.get("book_id", "")), _inteiro(payload.get("idx"))
        )

    # -- conectar celular (1.4.0) ------------------------------------------- #
    # So a janela liga, desliga e pareia. Nenhuma destas rotas existe no
    # servidor da rede: um celular nao pode parear outro nem ligar a opcao.
    @app.get("/api/celular")
    def celular() -> dict:
        return runtime.conexao.status()

    @app.post("/api/celular/permitir")
    def celular_permitir(payload: dict) -> dict:
        return runtime.conexao.permitir(bool(payload.get("permitir")))

    @app.post("/api/celular/parear")
    def celular_parear() -> dict:
        return runtime.conexao.novo_qr()

    @app.post("/api/celular/parear/cancelar")
    def celular_cancelar() -> dict:
        return runtime.conexao.cancelar_qr()

    @app.post("/api/celular/revogar")
    def celular_revogar(payload: dict) -> dict:
        return runtime.conexao.revogar(str(payload.get("id", "")))

    # -- verificar atualizacoes (1.5.0) ------------------------------------- #
    # A URL que o "Baixar" abre e montada no servidor; a pagina nao manda URL.
    @app.get("/api/atualizacao")
    def atualizacao() -> dict:
        return runtime.atualizacao.status()

    @app.post("/api/atualizacao/permitir")
    def atualizacao_permitir(payload: dict) -> dict:
        return runtime.atualizacao.permitir(bool(payload.get("permitir")))

    @app.post("/api/atualizacao/verificar")
    def atualizacao_verificar() -> dict:
        if not runtime.atualizacao.permitido:
            return {"ok": False, "erro": "a verificacao de atualizacoes esta desligada"}
        return runtime.atualizacao.verificar_em_fundo()

    @app.post("/api/atualizacao/abrir")
    def atualizacao_abrir() -> dict:
        return runtime.atualizacao.abrir_pagina()

    @app.post("/api/ouvir_aqui")
    def ouvir_aqui() -> dict:
        """O "Ouvir aqui" da barra do PC: traz o audio do celular de volta."""
        return runtime.ouvir_aqui()

    # -- eventos ------------------------------------------------------------ #
    @app.websocket("/ws")
    async def ws(websocket: WebSocket) -> None:
        # O `Host` tem que ser conferido AQUI: o middleware HTTP nao ve o
        # handshake do WebSocket (ver `_host_ok`). Sem isto, uma pagina servida
        # por um dominio que resolve pra 127.0.0.1 nao era barrada no `/ws` — o
        # socket ficava apoiado so no token.
        if not _host_ok(websocket.headers.get("host")):
            await websocket.close(code=4400)
            return
        if not _token_ok(app, websocket):
            await websocket.close(code=4403)
            return
        await websocket.accept()
        loop = asyncio.get_running_loop()
        fila: asyncio.Queue = asyncio.Queue(maxsize=MAX_FILA)

        def ao_evento(ev: dict) -> None:
            # Roda na thread do vigia: so empurra e volta. Nada de I/O aqui.
            def enfileirar() -> None:
                if fila.full():
                    with contextlib.suppress(asyncio.QueueEmpty):
                        fila.get_nowait()  # descarta o mais antigo
                fila.put_nowait(ev)

            # Loop ja fechando levanta RuntimeError; a inscricao morre no
            # `finally` logo em seguida, entao o evento perdido nao importa.
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(enfileirar)

        cancelar = runtime.bus.inscrever(ao_evento)
        # Retrato antes do primeiro evento: sem isto a tela fica vazia ate a
        # proxima mudanca, e com o player pausado a proxima mudanca nao vem.
        await websocket.send_json({"tipo": "status", **runtime.status()})

        async def enviar() -> None:
            while True:
                await websocket.send_json(await fila.get())

        tarefa = asyncio.create_task(enviar())
        try:
            while True:
                msg = await websocket.receive_json()
                # `to_thread` porque `comando` pode demorar (um seek limpa o
                # ring e o feeder acorda) e este loop tambem serve os eventos.
                resposta = await asyncio.to_thread(runtime.comando, msg)
                # O `eco` volta junto pra pagina saber a QUAL comando esta
                # resposta pertence. Sem ele a pagina so podia supor sucesso —
                # e supunha, o que fazia "Marcado." aparecer sem livro aberto.
                eco = msg.get("eco")
                if eco:
                    await websocket.send_json({"tipo": "resposta", **resposta, "eco": eco})
        except WebSocketDisconnect:
            pass
        except Exception:  # noqa: BLE001 - conexao caiu de forma feia; so limpa
            log.debug("websocket encerrado com erro", exc_info=True)
        finally:
            cancelar()
            tarefa.cancel()

    return app


def _e_pagina(caminho: str) -> bool:
    """E arquivo da interface (HTML/CSS/JS)? MP3 fica de fora — sao dezenas de
    MB por capitulo e revalidar cada um a toa seria trabalho de disco puro."""
    return caminho in LIVRES_EXATOS or caminho.startswith(LIVRES_PREFIXO)


def _inteiro(valor: Any) -> int:
    """JSON manda o que quiser. `-1` reprova em todo lugar que checa `idx < 0`."""
    try:
        return int(valor)
    except (TypeError, ValueError):
        return -1


def _livre(caminho: str) -> bool:
    """O caminho dispensa token? Exato ou prefixo — nunca `startswith("/")`."""
    return caminho in LIVRES_EXATOS or caminho.startswith(LIVRES_PREFIXO)


def _token_ok(app: FastAPI, req: Any) -> bool:
    """Aceita no cabecalho ou na query. A query existe porque o WebSocket do
    navegador nao deixa mandar cabecalho na abertura."""
    enviado = req.headers.get(CABECALHO_TOKEN) or req.query_params.get("t") or ""
    return secrets.compare_digest(str(enviado), str(app.state.token))


# --------------------------------------------------------------------------- #
#  Servidor
# --------------------------------------------------------------------------- #
class Servidor:
    """uvicorn numa thread, com a porta ja resolvida antes de subir.

    Thread e nao processo porque o `Runtime` (player, catalogo, cache) vive aqui
    dentro — e numa thread porque a janela do `pywebview` precisa da thread
    principal no Windows.

    A porta sai de um socket que **nos** abrimos e entregamos ao uvicorn. Pedir
    porta 0 e perguntar depois qual foi tambem funciona, mas obriga a esperar o
    servidor subir pra saber a URL; entregando o socket, a URL existe antes.
    """

    def __init__(
        self,
        runtime: Runtime,
        *,
        host: str = HOST_PADRAO,
        porta: int = 0,
        token: str = "",
        controle: Any = None,
    ) -> None:
        self.app = criar_app(runtime, token=token, controle=controle)
        self.host = host
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        # Sem SO_REUSEADDR: no Windows ele permite que outro processo roube uma
        # porta ja em uso, que e o oposto do que o nome sugere.
        self._sock.bind((host, porta))
        self.porta = self._sock.getsockname()[1]
        self._servidor: Any = None
        self._thread: threading.Thread | None = None

    @property
    def token(self) -> str:
        return str(self.app.state.token)

    @property
    def url(self) -> str:
        """A URL COM o token — e esta que se abre na janela ou no navegador."""
        return f"http://{self.host}:{self.porta}/?t={self.token}"

    def iniciar(self, *, timeout: float = 10.0) -> str:
        import uvicorn

        # `log_config=None` e obrigatorio, por dois motivos que se somam:
        #
        # 1. **Ele nao pode reconfigurar o nosso log.** O default do uvicorn e
        #    um `dictConfig` que troca formatter e handler dos loggers dele; o
        #    `logging_setup` deste projeto ja instalou o arquivo rotativo, que
        #    e a unica janela que a gente tem pra dentro da maquina dele.
        # 2. **Esse dictConfig QUEBRA o executavel de janela.** O
        #    `DefaultFormatter` pergunta `sys.stdout.isatty()` pra decidir se
        #    usa cor — e no `console=False` do PyInstaller `sys.stdout` e
        #    `None`. Vira `ValueError: Unable to configure formatter 'default'`
        #    dentro do `uvicorn.Config`, ou seja **antes** de o servidor subir:
        #    o app abria a caixa "Unhandled exception in script" e morria, toda
        #    vez, no unico executavel que ele usa. Medido no primeiro build do
        #    M9 (2026-09-28). Sem console ninguem ve o traceback, e do fonte
        #    isto nunca acontece.
        cfg = uvicorn.Config(self.app, log_level="warning", access_log=False, log_config=None)
        self._servidor = uvicorn.Server(cfg)
        # `install_signal_handlers` so funciona na thread principal; sem isto o
        # uvicorn levanta ValueError ao subir aqui.
        self._servidor.install_signal_handlers = lambda: None
        self._thread = threading.Thread(
            target=self._servidor.run,
            kwargs={"sockets": [self._sock]},
            name="ui-server",
            daemon=True,
        )
        self._thread.start()

        espera = threading.Event()
        restante = timeout
        while restante > 0:
            if getattr(self._servidor, "started", False):
                return self.url
            espera.wait(0.02)
            restante -= 0.02
        raise RuntimeError("o servidor local nao subiu a tempo")

    def parar(self, *, timeout: float = 5.0) -> None:
        if self._servidor is not None:
            self._servidor.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=timeout)
        with contextlib.suppress(OSError):
            self._sock.close()

    def __enter__(self) -> Servidor:
        self.iniciar()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.parar()
