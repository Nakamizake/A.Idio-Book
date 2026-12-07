"""O servidor da rede: HTTPS, so IP privado, so celular pareado, so catalogo.

E um SEGUNDO servidor, com app proprio, e nao rotas a mais no `ui/server.py`.
Os dois tem modelos de ameaca opostos e nao devem dividir regra nenhuma:

| | `ui/server.py` | este |
|---|---|---|
| quem fala | a janela do app, no mesmo PC | um celular, pela rede |
| escuta em | 127.0.0.1 | todas as placas, filtrando IP privado |
| prova de identidade | token por execucao, na URL da janela | token por aparelho, so no cabecalho |
| o que expoe | tudo que a janela faz | catalogo, leitura e controle — nunca ajustes, pastas, disco |
| transporte | HTTP (loopback nao sai da maquina) | HTTPS com certificado pinado no QR |

## O que NAO existe aqui, de proposito

Nenhuma rota recebe ou devolve caminho de arquivo. Nada de `/ajustes` (as
pastas da biblioteca moram la), de `/disco`, de `/abrir_pasta`, de `/varrer`,
de `/mp3`. O celular ve o que a Biblioteca do PC mostra, e so. E mensagem de
erro que cite caminho (o `abrir` de um livro em HD desligado cita) e trocada
por uma generica antes de sair — ver `_sem_caminho`.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
import socket
import threading
import urllib.parse
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response

from aidiobook.conexao import certificado, rede
from aidiobook.conexao.pareamento import Pareamento

if TYPE_CHECKING:
    from aidiobook.ui.runtime import Runtime

log = logging.getLogger(__name__)

VERSAO_API = 1
MAX_FILA = 256
# Eventos que o celular recebe. Lista branca: `medidor`, `disco`, `erro` e o
# resto ficam no PC — `erro` em especial pode citar caminho de arquivo.
EVENTOS_DO_CELULAR = frozenset({"agora", "leitura", "ouvidas", "livro", "saida", "controle"})
LIVRE = "/v1/parear"
ERRO_GENERICO = "o PC nao conseguiu fazer isso agora"
# O corpo maior que o celular manda tem poucas centenas de bytes. Sem teto,
# um `POST /v1/parear` de gigabytes (unica rota antes do token) esgotaria a
# memoria do app inteiro, player incluso (auditoria de 2026-12-05).
MAX_CORPO = 4096
MAX_CONEXOES = 32
MAX_TEXTO = 200  # qualquer string que venha da rede e caiba num comando
# O que o celular pode pedir por `/v1/comando`: tocar e navegar. `marcar` e o
# resto que um dia entrar no `Runtime.comando` ficam so pro PC ate alguem
# decidir que o celular pode.
VERBOS_DO_CELULAR = frozenset(
    {
        "tocar",
        "pausar",
        "retomar",
        "alternar",
        "parar",
        "proxima_frase",
        "frase_anterior",
        "proximo_capitulo",
        "capitulo_anterior",
        "ir_para",
        "pular",
        "velocidade",
        "acelerar",
    }
)


class LimiteDeCorpo:
    """ASGI: recusa corpo acima de `MAX_CORPO`, declarado OU em pedacos.

    O `Content-Length` sozinho nao basta: corpo `chunked` nao o declara, e o
    uvicorn nao poe teto em nenhum dos dois. Os corpos legitimos sao minusculos,
    entao o corpo inteiro e lido AQUI, contando, antes de o app ver qualquer
    coisa — e o app recebe a copia. Nada de excecao atravessando a pilha de
    middlewares do Starlette.
    """

    def __init__(self, app: Any, limite: int = MAX_CORPO) -> None:
        self.app = app
        self.limite = limite

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        for nome, valor in scope.get("headers", []):
            if nome == b"content-length":
                try:
                    grande = int(valor) > self.limite
                except ValueError:
                    grande = True
                if grande:
                    await self._recusar(send)
                    return
        partes: list[bytes] = []
        lidos = 0
        while True:
            msg = await receive()
            if msg["type"] != "http.request":
                return  # o cliente desistiu no meio; nao ha a quem responder
            corpo = msg.get("body", b"")
            lidos += len(corpo)
            if lidos > self.limite:
                await self._recusar(send)
                return
            partes.append(corpo)
            if not msg.get("more_body", False):
                break
        entregue = False

        async def replay() -> dict:
            nonlocal entregue
            if not entregue:
                entregue = True
                return {"type": "http.request", "body": b"".join(partes), "more_body": False}
            return await receive()  # depois do corpo, so a desconexao

        await self.app(scope, replay, send)

    @staticmethod
    async def _recusar(send: Any) -> None:
        corpo = b'{"erro":"pedido grande demais"}'
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(corpo)).encode()),
                    (b"connection", b"close"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": corpo})


def _sem_caminho(resposta: dict) -> dict:
    """Troca mensagem de erro que pareca ter caminho por uma generica."""
    erro = str(resposta.get("erro", ""))
    if "\\" in erro or "/" in erro:
        return {**resposta, "erro": ERRO_GENERICO}
    return resposta


def _token(cabecalhos: Any) -> str:
    valor = str(cabecalhos.get("authorization") or "")
    prefixo = "bearer "
    return valor[len(prefixo) :].strip() if valor.lower().startswith(prefixo) else ""


def _chegou_pela_casa(scope: Any, redes: rede.RedesDaCasa) -> bool:
    """As duas perguntas do `rede`: celular de rede local, placa do PC Privada.

    `scope["server"]` e o endereco do PC NESTA conexao (o socket escuta em
    0.0.0.0, mas cada conexao aceita tem o IP concreto da placa por onde veio).
    """
    cliente = scope.get("client") or ("", 0)
    servidor = scope.get("server") or ("", 0)
    return rede.ip_local(cliente[0]) and redes.confia(servidor[0])


def criar_app(
    runtime: Runtime, pareamento: Pareamento, *, nome_pc: str, redes: rede.RedesDaCasa
) -> FastAPI:
    app = FastAPI(title="A.Idio Book (rede)", docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def guarda(request: Request, chamar: Any) -> Any:
        if not _chegou_pela_casa(request.scope, redes):
            return JSONResponse({"erro": "so a rede local"}, status_code=403)
        if request.url.path != LIVRE:
            disp = pareamento.autenticar(_token(request.headers))
            if disp is None:
                return JSONResponse({"erro": "celular nao pareado"}, status_code=401)
            request.state.disp = disp
        return await chamar(request)

    # -- pareamento --------------------------------------------------------- #
    @app.post(LIVRE)
    def parear(request: Request, payload: dict) -> dict:
        r = pareamento.parear(
            payload.get("codigo"),
            payload.get("nome"),
            lembrar=bool(payload.get("lembrar")),
            origem=request.client.host if request.client else "",
        )
        if r is None:
            # Mesma resposta pra codigo errado, vencido ou inexistente: quem
            # chuta nao aprende nada sobre qual dos tres foi.
            raise HTTPException(status_code=403, detail="codigo invalido ou vencido")
        disp, token = r
        runtime.bus.publicar("celular", evento="pareado", nome=disp.nome)
        return {"token": token, "id": disp.id, "nome": disp.nome, "pc": nome_pc, "api": VERSAO_API}

    @app.get("/v1/eu")
    def eu(request: Request) -> dict:
        d = request.state.disp
        return {"id": d.id, "nome": d.nome, "pc": nome_pc, "api": VERSAO_API}

    @app.post("/v1/sair")
    def sair(request: Request) -> dict:
        """O celular esquece este PC: o PC esquece o celular tambem."""
        d = request.state.disp
        runtime.soltar_celular(d.id)
        pareamento.revogar(d.id)
        runtime.bus.publicar("celular", evento="removido", nome=d.nome)
        return {"ok": True}

    # -- catalogo ----------------------------------------------------------- #
    @app.get("/v1/biblioteca")
    def biblioteca(busca: str = "") -> dict:
        # `todos` nao vem da rede: o celular ve o que a Biblioteca do PC mostra
        # por padrao, nem gibi nem artbook a mais.
        return runtime.biblioteca(busca=busca)

    @app.get("/v1/continuar")
    def continuar() -> dict:
        return {"livros": runtime.continuar()}

    # -- livro -------------------------------------------------------------- #
    @app.post("/v1/abrir")
    def abrir(payload: dict) -> dict:
        return _sem_caminho(runtime.abrir(str(payload.get("book_id", ""))))

    @app.get("/v1/status")
    def status() -> dict:
        return runtime.status()

    @app.get("/v1/capitulos")
    def capitulos() -> dict:
        return runtime.capitulos()

    @app.get("/v1/capitulo/{idx}")
    def capitulo(idx: int) -> dict:
        if idx < 0:
            raise HTTPException(status_code=404, detail="capitulo inexistente")
        return runtime.texto_do_capitulo(idx)

    @app.get("/v1/leitura")
    def leitura() -> dict:
        return runtime.leitura()

    @app.get("/v1/trilha")
    def trilha() -> dict:
        return runtime.trilha_resumo()

    # -- controle e saida --------------------------------------------------- #
    @app.post("/v1/comando")
    def comando(request: Request, payload: dict) -> dict:
        if payload.get("verbo") not in VERBOS_DO_CELULAR:
            raise HTTPException(status_code=422, detail="comando desconhecido")
        if any(isinstance(v, str) and len(v) > MAX_TEXTO for v in payload.values()):
            raise HTTPException(status_code=422, detail="texto grande demais")
        return _sem_caminho(runtime.comando(payload, origem=request.state.disp.id))

    @app.post("/v1/ouvir_aqui")
    def ouvir_aqui(request: Request) -> dict:
        """'Ouvir aqui' no celular: o audio sai do PC e vem pra ca."""
        return runtime.ouvir_no_celular(request.state.disp)

    @app.post("/v1/ouvir_no_pc")
    def ouvir_no_pc(request: Request) -> dict:
        if not runtime.ouve_neste(request.state.disp):
            return {"ok": True}
        return runtime.ouvir_aqui()

    @app.post("/v1/posicao")
    def posicao(request: Request, payload: dict) -> dict:
        try:
            ord_ = int(payload.get("ord"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="esperado {'ord': int}") from None
        return runtime.posicao_remota(request.state.disp, ord_, bool(payload.get("tocando")))

    @app.get("/v1/audio/{ord_}")
    def audio(request: Request, ord_: int) -> Response:
        r = runtime.audio_remoto(request.state.disp, ord_)
        if isinstance(r, dict):
            codigo = 409 if "saida" in r else 404
            return JSONResponse(_sem_caminho(r), status_code=codigo)
        wav, meta = r
        cabecalhos = {"X-Ord": str(meta["ord"]), "X-Capitulo": str(meta["capitulo"])}
        if meta["proximo"] is not None:
            cabecalhos["X-Proximo"] = str(meta["proximo"])
        return Response(content=wav, media_type="audio/wav", headers=cabecalhos)

    # -- eventos ------------------------------------------------------------ #
    @app.websocket("/v1/eventos")
    async def eventos(websocket: WebSocket) -> None:
        # O middleware HTTP nao ve o handshake do WebSocket (licao 108): as
        # duas travas sao repetidas aqui, pela mesma funcao.
        if not _chegou_pela_casa(websocket.scope, redes):
            await websocket.close(code=4403)
            return
        disp = pareamento.autenticar(_token(websocket.headers))
        if disp is None:
            await websocket.close(code=4401)
            return
        await websocket.accept()
        loop = asyncio.get_running_loop()
        fila: asyncio.Queue = asyncio.Queue(maxsize=MAX_FILA)

        def ao_evento(ev: dict) -> None:
            tipo = ev.get("tipo")
            if tipo not in EVENTOS_DO_CELULAR:
                return
            if tipo == "controle":
                if ev.get("para") != disp.id:
                    return
                ev = {k: v for k, v in ev.items() if k != "para"}

            def enfileirar() -> None:
                if fila.full():
                    with contextlib.suppress(asyncio.QueueEmpty):
                        fila.get_nowait()
                fila.put_nowait(ev)

            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(enfileirar)

        async def enviar() -> None:
            while True:
                ev = await fila.get()
                # Revogado no meio da conexao: a proxima mensagem ja nao sai.
                if pareamento.por_id(disp.id) is None:
                    await websocket.close(code=4401)
                    return
                await websocket.send_json(ev)

        cancelar = runtime.bus.inscrever(ao_evento)
        # "Conectado" = o `controle` tem por onde chegar. Dentro do try: se o
        # celular cair ja no primeiro envio, o finally desfaz as duas coisas.
        runtime.celular_conectou(disp.id)
        tarefa: asyncio.Task | None = None
        try:
            await websocket.send_json({"tipo": "status", **runtime.status()})
            tarefa = asyncio.create_task(enviar())
            while True:
                # O celular nao manda nada por aqui (comando vai por POST, que
                # tem resposta). Ler so serve pra perceber a desconexao.
                await websocket.receive_text()
        except WebSocketDisconnect:
            pass
        except Exception:  # noqa: BLE001
            log.debug("websocket do celular encerrado com erro", exc_info=True)
        finally:
            cancelar()
            runtime.celular_desconectou(disp.id)
            if tarefa is not None:
                tarefa.cancel()

    # Por fora de tudo: o teto vale antes de o FastAPI ler o JSON.
    app.add_middleware(LimiteDeCorpo)
    return app


class ServidorDaRede:
    """uvicorn com TLS numa thread, no mesmo molde do `ui.server.Servidor`."""

    def __init__(self, app: FastAPI, *, porta: int, cert: certificado.Certificado) -> None:
        self.app = app
        self.porta = porta
        self._cert = cert
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        # Sem SO_REUSEADDR, pelo mesmo motivo do servidor local.
        self._sock.bind(("0.0.0.0", porta))  # noqa: S104 - filtrado por IP no middleware
        self.porta = self._sock.getsockname()[1]
        self._servidor: Any = None
        self._thread: threading.Thread | None = None

    def iniciar(self, *, timeout: float = 10.0) -> None:
        import uvicorn

        cfg = uvicorn.Config(
            self.app,
            log_level="warning",
            access_log=False,
            log_config=None,  # licao 93, igual ao servidor local
            ssl_keyfile=str(self._cert.chave),
            ssl_certfile=str(self._cert.cert),
            # O IP do cliente e a primeira trava, entao vem SO do socket. O
            # padrao do uvicorn confia em `X-Forwarded-For` vindo de 127.0.0.1
            # (ou de quem a variavel FORWARDED_ALLOW_IPS mandar): um programa
            # local se passaria por IP da casa (auditoria de 2026-12-05).
            proxy_headers=False,
            forwarded_allow_ips="",
            server_header=False,
            limit_concurrency=MAX_CONEXOES,
        )
        self._servidor = uvicorn.Server(cfg)
        self._servidor.install_signal_handlers = lambda: None
        self._thread = threading.Thread(
            target=self._servidor.run,
            kwargs={"sockets": [self._sock]},
            name="rede-server",
            daemon=True,
        )
        self._thread.start()
        espera = threading.Event()
        restante = timeout
        while restante > 0:
            if getattr(self._servidor, "started", False):
                return
            if not self._thread.is_alive():
                break
            espera.wait(0.02)
            restante -= 0.02
        self.parar()
        raise OSError("o servidor da rede nao subiu")

    def parar(self, *, timeout: float = 5.0) -> None:
        if self._servidor is not None:
            self._servidor.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=timeout)
        with contextlib.suppress(OSError):
            self._sock.close()


class Conexao:
    """Liga, desliga e descreve o "Conectar celular". A tela de Ajustes fala com isto."""

    def __init__(self, runtime: Runtime) -> None:
        self._rt = runtime
        self._lock = threading.RLock()
        self._servidor: ServidorDaRede | None = None
        self._cert: certificado.Certificado | None = None
        self._pareamento: Pareamento | None = None
        self._redes: rede.RedesDaCasa | None = None
        self._erro = ""
        self.nome_pc = socket.gethostname() or "PC"

    @property
    def pareamento(self) -> Pareamento:
        with self._lock:
            if self._pareamento is None:
                from aidiobook import paths

                self._pareamento = Pareamento(paths.dir_conexao())
            return self._pareamento

    @property
    def ligado(self) -> bool:
        return self._servidor is not None

    # -- ligar e desligar --------------------------------------------------- #
    def iniciar_se_permitido(self) -> None:
        if self._rt.cfg.app.celular.permitir:
            self._ligar()

    def _ligar(self) -> None:
        from aidiobook import paths

        with self._lock:
            if self._servidor is not None:
                return
            self._erro = ""
            porta = int(self._rt.cfg.app.celular.porta)
            try:
                self._cert = certificado.garantir(paths.dir_conexao())
                redes = rede.RedesDaCasa()
                app = criar_app(self._rt, self.pareamento, nome_pc=self.nome_pc, redes=redes)
                srv = ServidorDaRede(app, porta=porta, cert=self._cert)
                srv.iniciar()
            except (OSError, OverflowError, ValueError) as exc:
                # OverflowError: porta fora de 0..65535 num app.yaml editado a mao.
                self._erro = f"nao consegui abrir a porta {porta} na rede ({exc})"
                log.warning("conectar celular: %s", self._erro)
                return
            redes.iniciar()
            self._servidor, self._redes = srv, redes
            log.info(
                "conectar celular: escutando na porta %d (%s)",
                porta,
                ", ".join(rede.enderecos_do_pc()),
            )

    def _desligar(self) -> None:
        with self._lock:
            srv, self._servidor = self._servidor, None
            redes, self._redes = self._redes, None
            if self._pareamento is not None:
                self._pareamento.cancelar_codigo()
        if redes is not None:
            redes.parar()
        if srv is not None:
            srv.parar()
            log.info("conectar celular: desligado")
        # Audio no celular e servidor desligado = ninguem mais toca. Volta pro
        # PC, pausado (ver `Runtime.soltar_celular`).
        saida = self._rt.saida()
        if not saida["no_pc"]:
            self._rt.soltar_celular(saida["id"])

    def permitir(self, sim: bool) -> dict:
        """O interruptor da tela. Grava a escolha, e liga ou desliga na hora."""
        from aidiobook.settings import gravar_config_usuario, load_config

        try:
            gravar_config_usuario("app.yaml", {"celular": {"permitir": bool(sim)}})
            self._rt.cfg = load_config()
        except Exception as exc:  # noqa: BLE001 - disco cheio, permissao
            log.exception("nao consegui gravar a opcao do celular")
            return {"ok": False, "erro": f"nao consegui salvar: {exc}"}
        if sim:
            self._ligar()
        else:
            self._desligar()
        self._avisar()
        return {"ok": not (sim and self._erro), **self.status()}

    # -- pareamento --------------------------------------------------------- #
    def novo_qr(self) -> dict:
        """Um codigo de pareamento novo, ja desenhado como QR (PNG em data URI).

        PNG e nao SVG: a pagina mostra por `<img src>`, e SVG inline exigiria
        `innerHTML` — que a UI inteira evita (auditoria de 2026-10-02).
        """
        import segno

        redes = self._redes
        if not self.ligado or self._cert is None or redes is None:
            return {"ok": False, "erro": "ligue 'Permitir conectar o celular' primeiro"}
        if not rede.enderecos_do_pc():
            return {"ok": False, "erro": "este PC nao parece estar numa rede local (Wi-Fi ou cabo)"}
        # Na hora de parear, resposta fresca do Windows (nao a de ate 30 s atras).
        privadas = redes.atualizar()
        enderecos = [ip for ip in rede.enderecos_do_pc() if ip in privadas]
        if not enderecos:
            return {"ok": False, "erro": _aviso_de_rede(redes)}
        codigo, expira = self.pareamento.novo_codigo()
        consulta = urllib.parse.urlencode(
            {
                "v": VERSAO_API,
                "h": ",".join(enderecos),
                "p": self._servidor.porta if self._servidor else 0,
                "f": self._cert.impressao,
                "c": codigo,
                "n": self.nome_pc,
            }
        )
        qr = segno.make(f"aidiobook://parear?{consulta}", error="m")
        png = qr.png_data_uri(scale=6, border=2)
        return {"ok": True, "qr": png, "expira_em": expira, "enderecos": enderecos}

    def cancelar_qr(self) -> dict:
        self.pareamento.cancelar_codigo()
        return {"ok": True}

    def revogar(self, id_: str) -> dict:
        self._rt.soltar_celular(id_)
        if not self.pareamento.revogar(str(id_)):
            return {"ok": False, "erro": "celular desconhecido"}
        self._avisar()
        return {"ok": True, **self.status()}

    # -- retrato ------------------------------------------------------------ #
    def status(self) -> dict:
        with self._lock:
            ligado, erro, cert = self._servidor is not None, self._erro, self._cert
            redes = self._redes
        enderecos: list[str] = []
        aviso = ""
        if ligado and redes is not None:
            enderecos = [ip for ip in rede.enderecos_do_pc() if ip in redes.ips]
            # Ainda perguntando (`None`) nao e aviso: e o primeiro segundo do app.
            if not enderecos and redes.respondeu is not None and rede.enderecos_do_pc():
                aviso = _aviso_de_rede(redes)
        return {
            "permitido": bool(self._rt.cfg.app.celular.permitir),
            "ligado": ligado,
            "erro": erro,
            "aviso_rede": aviso,
            "porta": int(self._rt.cfg.app.celular.porta),
            "enderecos": enderecos,
            # Mostrada na tela pra ele poder conferir com a do celular, se quiser.
            "impressao": _impressao_curta(cert.impressao) if cert else "",
            "pc": self.nome_pc,
            "aguardando": self.pareamento.aguardando,
            "dispositivos": self.pareamento.listar(),
            "saida": self._rt.saida(),
        }

    def _avisar(self) -> None:
        self._rt.bus.publicar("celular", evento="estado")

    def fechar(self) -> None:
        self._desligar()
        if self._pareamento is not None:
            self._pareamento.fechar()


def _aviso_de_rede(redes: rede.RedesDaCasa) -> str:
    # Com acento: e a unica mensagem daqui que ensina ele a fazer algo no Windows.
    if redes.respondeu is False:
        return "não consegui confirmar com o Windows que esta é a rede da sua casa"
    return (
        "o Windows marca esta rede como Pública, então o celular não conecta por ela. "
        "Se for a rede da sua casa, mude para Privada em Configurações > Rede e "
        "Internet > (sua conexão) > Tipo de perfil de rede"
    )


def _impressao_curta(hexa: str) -> str:
    """Os primeiros 10 bytes em base32 — legivel em voz alta, se precisar."""
    return base64.b32encode(bytes.fromhex(hexa)[:10]).decode("ascii").rstrip("=")
