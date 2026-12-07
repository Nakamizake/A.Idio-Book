"""Conectar o celular (1.4.0): as travas, uma por uma, e a troca de saida.

A ordem segue a do modulo: rede (quem pode falar), certificado (quem e o PC),
pareamento (quem e o celular), servidor (o que ele pode pedir) e, por fim, o
runtime com o audio indo e voltando entre o PC e o celular.

Cada trava tem um teste que a faz RECUSAR alguma coisa. Trava que so tem teste
do caminho feliz e comentario (licao 101).
"""

from __future__ import annotations

import hashlib
import io
import json
import socket
import ssl
import time
import wave

import numpy as np
import pytest
from fastapi.testclient import TestClient

from aidiobook.conexao import certificado, rede
from aidiobook.conexao.pareamento import MAX_TENTATIVAS, VALIDADE_CODIGO_S, Pareamento
from aidiobook.conexao.servidor import ERRO_GENERICO, MAX_CORPO, criar_app
from aidiobook.library.catalog import Catalogo
from aidiobook.player.engine import DispositivoNulo, Estado
from aidiobook.ui.runtime import Runtime

CASA = ("192.168.0.20", 50000)
TEXTO = "\n\n".join(
    f"Capítulo {n}\n\n" + " ".join(f"Esta é a frase {k} do capítulo {n}." for k in range(1, 5))
    for n in ("um", "dois", "três")
)
BOOK = "f" * 64


# --------------------------------------------------------------------------- #
#  rede
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "ip",
    ["192.168.0.5", "10.1.2.3", "172.16.0.1", "172.31.255.254", "::ffff:192.168.1.9", "fd12::1"],
)
def test_ip_de_rede_da_casa_passa(ip):
    assert rede.ip_local(ip)


@pytest.mark.parametrize(
    "ip",
    [
        "8.8.8.8",  # internet
        "172.32.0.1",  # logo fora do 172.16/12
        "100.64.0.1",  # CGNAT da operadora, nao e a casa dele
        "127.0.0.1",  # loopback: o celular nunca chega por aqui
        "169.254.10.10",  # link-local: DHCP que falhou
        "fe80::1",
        "::ffff:8.8.8.8",  # internet embrulhada em IPv6
        "testclient",
        "",
        None,
    ],
)
def test_o_resto_do_mundo_nao_passa(ip):
    assert not rede.ip_local(ip)


# --------------------------------------------------------------------------- #
#  certificado
# --------------------------------------------------------------------------- #
def test_certificado_e_gerado_uma_vez_e_a_impressao_e_do_der(tmp_path):
    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import Encoding

    c1 = certificado.garantir(tmp_path)
    c2 = certificado.garantir(tmp_path)
    assert c1.impressao == c2.impressao  # nao refaz: os celulares pinaram este
    der = x509.load_pem_x509_certificate(c1.cert.read_bytes()).public_bytes(Encoding.DER)
    assert c1.impressao == hashlib.sha256(der).hexdigest()


def test_certificado_estragado_e_refeito(tmp_path):
    c1 = certificado.garantir(tmp_path)
    c1.cert.write_text("lixo", encoding="utf-8")
    c2 = certificado.garantir(tmp_path)
    assert c2.impressao != c1.impressao
    assert certificado.impressao_de(c2.cert.read_bytes()) == c2.impressao


# --------------------------------------------------------------------------- #
#  pareamento
# --------------------------------------------------------------------------- #
class Relogio:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def test_codigo_certo_pareia_uma_vez_so(tmp_path):
    p = Pareamento(tmp_path)
    codigo, _ = p.novo_codigo()
    r = p.parear(codigo, "Poco", lembrar=True)
    assert r is not None
    disp, token = r
    assert p.autenticar(token).id == disp.id
    assert p.parear(codigo, "Outro", lembrar=True) is None  # uso unico


def test_codigo_vencido_nao_pareia(tmp_path):
    relogio = Relogio()
    p = Pareamento(tmp_path, relogio=relogio)
    codigo, _ = p.novo_codigo()
    relogio.t += VALIDADE_CODIGO_S + 1
    assert p.parear(codigo, "Poco", lembrar=True) is None


def test_chutes_errados_bloqueiam_quem_chutou(tmp_path):
    p = Pareamento(tmp_path)
    codigo, _ = p.novo_codigo()
    for _ in range(MAX_TENTATIVAS):
        assert p.parear("chute", "x", lembrar=False, origem="192.168.0.66") is None
    # Nem o codigo certo vale mais VINDO DAQUELE ENDERECO.
    assert p.parear(codigo, "Poco", lembrar=False, origem="192.168.0.66") is None


def test_vizinho_mandando_lixo_nao_impede_o_celular_dele_de_parear(tmp_path):
    """Auditoria de 2026-12-05: matar o codigo apos N erros deixava qualquer
    aparelho da rede derrubar todo QR em milissegundos, sem saber nada."""
    p = Pareamento(tmp_path)
    codigo, _ = p.novo_codigo()
    for _ in range(MAX_TENTATIVAS * 10):
        assert p.parear("lixo", "x", lembrar=False, origem="192.168.0.66") is None
    assert p.parear(codigo, "Poco", lembrar=False, origem="192.168.0.20") is not None


def test_qr_novo_zera_o_bloqueio(tmp_path):
    p = Pareamento(tmp_path)
    p.novo_codigo()
    for _ in range(MAX_TENTATIVAS):
        p.parear("chute", "x", lembrar=False, origem="192.168.0.20")
    codigo, _ = p.novo_codigo()
    assert p.parear(codigo, "Poco", lembrar=False, origem="192.168.0.20") is not None


def test_sem_codigo_na_tela_nada_pareia(tmp_path):
    assert Pareamento(tmp_path).parear("", "Poco", lembrar=True) is None


def test_o_disco_guarda_hash_nunca_o_token(tmp_path):
    p = Pareamento(tmp_path)
    codigo, _ = p.novo_codigo()
    _, token = p.parear(codigo, "Poco", lembrar=True)
    texto = (tmp_path / "dispositivos.json").read_text(encoding="utf-8")
    assert token not in texto
    assert hashlib.sha256(token.encode()).hexdigest() in texto
    # E o hash serve: outro processo (o app reaberto) reconhece o celular.
    assert Pareamento(tmp_path).autenticar(token) is not None


def test_celular_nao_lembrado_some_quando_o_app_fecha(tmp_path):
    p = Pareamento(tmp_path)
    codigo, _ = p.novo_codigo()
    _, token = p.parear(codigo, "Emprestado", lembrar=False)
    assert p.autenticar(token) is not None
    p.fechar()
    assert Pareamento(tmp_path).autenticar(token) is None


def test_revogar_derruba_o_token(tmp_path):
    p = Pareamento(tmp_path)
    codigo, _ = p.novo_codigo()
    disp, token = p.parear(codigo, "Poco", lembrar=True)
    assert p.revogar(disp.id)
    assert p.autenticar(token) is None
    assert Pareamento(tmp_path).autenticar(token) is None


def test_nome_vindo_da_rede_e_limpo(tmp_path):
    p = Pareamento(tmp_path)
    codigo, _ = p.novo_codigo()
    disp, _ = p.parear(codigo, "Poco\n\x00F8" + "x" * 100, lembrar=False)
    assert "\n" not in disp.nome and "\x00" not in disp.nome
    assert len(disp.nome) <= 40


def test_lista_estragada_nao_derruba_nada(tmp_path):
    (tmp_path / "dispositivos.json").write_text("{nao e json", encoding="utf-8")
    assert Pareamento(tmp_path).listar() == []


# --------------------------------------------------------------------------- #
#  servidor da rede
# --------------------------------------------------------------------------- #
@pytest.fixture
def catalogo():
    return Catalogo(":memory:")


@pytest.fixture
def runtime(catalogo):
    rt = Runtime(catalogo=catalogo, dispositivo=DispositivoNulo())
    yield rt
    rt.fechar()


@pytest.fixture
def livro(tmp_path):
    p = tmp_path / "livro.txt"
    p.write_text(TEXTO, encoding="utf-8")
    return p


@pytest.fixture
def pareamento(tmp_path):
    return Pareamento(tmp_path / "conexao")


def _redes(*ips):
    """Redes Privadas de mentira. O `TestClient` diz que o PC e `testserver`."""
    r = rede.RedesDaCasa(consulta=lambda: set(ips))
    r.atualizar()
    return r


def _cliente(runtime, pareamento, client=CASA, redes=None):
    app = criar_app(runtime, pareamento, nome_pc="PC", redes=redes or _redes("testserver"))
    return TestClient(app, client=client)


def _parear(pareamento, nome="Poco"):
    codigo, _ = pareamento.novo_codigo()
    return pareamento.parear(codigo, nome, lembrar=False)


def test_parear_pela_rede_e_usar_o_token(runtime, pareamento):
    with _cliente(runtime, pareamento) as c:
        codigo, _ = pareamento.novo_codigo()
        r = c.post("/v1/parear", json={"codigo": codigo, "nome": "Poco", "lembrar": True})
        assert r.status_code == 200
        token = r.json()["token"]
        eu = c.get("/v1/eu", headers={"Authorization": f"Bearer {token}"})
        assert eu.status_code == 200 and eu.json()["nome"] == "Poco"
        # O mesmo codigo de novo: recusado, e com a mesma cara de codigo errado.
        r2 = c.post("/v1/parear", json={"codigo": codigo, "nome": "Outro"})
        assert r2.status_code == 403


def test_sem_token_nada_responde(runtime, pareamento):
    with _cliente(runtime, pareamento) as c:
        for rota in ("/v1/biblioteca", "/v1/status", "/v1/trilha", "/v1/audio/1"):
            assert c.get(rota).status_code == 401, rota
        assert c.get("/v1/biblioteca", headers={"Authorization": "Bearer chute"}).status_code == 401


def test_token_valido_vindo_de_fora_da_casa_e_recusado(runtime, pareamento):
    """Token certo NAO basta: o IP tem que ser da rede local. Token valido de
    proposito — se so o token barrasse, este teste passaria com o filtro fora."""
    _, token = _parear(pareamento)
    with _cliente(runtime, pareamento, client=("8.8.8.8", 4000)) as c:
        r = c.get("/v1/biblioteca", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 403
        # Nem o pareamento, que e a unica rota sem token.
        assert c.post("/v1/parear", json={"codigo": "x"}).status_code == 403


def test_bloqueio_por_chute_vale_pela_rede_com_o_ip_do_socket(runtime, pareamento):
    codigo, _ = pareamento.novo_codigo()
    with _cliente(runtime, pareamento, client=("192.168.0.66", 1)) as vizinho:
        for _ in range(MAX_TENTATIVAS):
            assert vizinho.post("/v1/parear", json={"codigo": "x"}).status_code == 403
        assert vizinho.post("/v1/parear", json={"codigo": codigo}).status_code == 403
    with _cliente(runtime, pareamento) as dono:
        assert dono.post("/v1/parear", json={"codigo": codigo, "nome": "Poco"}).status_code == 200


def test_corpo_grande_e_recusado_antes_de_ser_lido(runtime, pareamento):
    """Auditoria de 2026-12-05: `/v1/parear` le corpo antes do token."""
    with _cliente(runtime, pareamento) as c:
        r = c.post(
            "/v1/parear",
            content=b"x" * (MAX_CORPO + 1),
            headers={"Content-Type": "application/json"},
        )
        assert r.status_code == 413
        # Em pedacos, sem Content-Length: o teto vale do mesmo jeito.
        pedacos = (b"x" * 1024 for _ in range(MAX_CORPO // 1024 + 2))
        r = c.post("/v1/parear", content=pedacos, headers={"Content-Type": "application/json"})
        assert r.status_code == 413
        # E o pedido normal continua passando pelo replay do corpo.
        codigo, _ = pareamento.novo_codigo()
        assert c.post("/v1/parear", json={"codigo": codigo, "nome": "Poco"}).status_code == 200


def test_celular_so_manda_os_verbos_de_tocar_e_navegar(runtime, pareamento, monkeypatch):
    _, token = _parear(pareamento)
    chamados = []
    monkeypatch.setattr(
        runtime, "comando", lambda msg, origem=None: chamados.append(msg) or {"ok": True}
    )
    cab = {"Authorization": f"Bearer {token}"}
    with _cliente(runtime, pareamento) as c:
        assert (
            c.post("/v1/comando", json={"verbo": "marcar", "nota": "x"}, headers=cab).status_code
            == 422
        )
        assert c.post("/v1/comando", json={"verbo": "inventado"}, headers=cab).status_code == 422
        longo = {"verbo": "tocar", "lixo": "x" * 1000}  # cabe no corpo, nao no texto
        assert c.post("/v1/comando", json=longo, headers=cab).status_code == 422
        assert c.post("/v1/comando", json={"verbo": "pausar"}, headers=cab).status_code == 200
    assert chamados == [{"verbo": "pausar"}]


def test_raiz_da_biblioteca_vai_pelo_nome_nunca_pelo_caminho():
    """Auditoria de 2026-12-05: raiz UNC tem `.name` vazio, e `str(raiz)`
    mandava o nome do servidor pro celular."""
    from pathlib import Path

    from aidiobook.ui.runtime import pasta_na_biblioteca

    raizes = [Path(r"\\SERVIDOR\Livros"), Path("D:\\"), Path(r"E:\Outros")]
    assert pasta_na_biblioteca(Path(r"\\SERVIDOR\Livros\Ficcao\a.pdf"), raizes) == [
        "Livros",
        "Ficcao",
    ]
    assert pasta_na_biblioteca(Path(r"D:\Contos\b.pdf"), raizes) == ["D:", "Contos"]
    for partes in (pasta_na_biblioteca(Path(r"\\SERVIDOR\Livros\c.pdf"), raizes),):
        assert not any("\\" in x or "/" in x or "SERVIDOR" in x for x in partes)


def test_pedido_que_chega_por_rede_publica_e_recusado_mesmo_com_token(runtime, pareamento):
    """Wi-Fi do cafe tambem da 192.168.x.x. Celular de IP privado, token
    valido, mas a placa do PC por onde chegou o Windows marca Publica: nao."""
    _, token = _parear(pareamento)
    cab = {"Authorization": f"Bearer {token}"}
    with _cliente(runtime, pareamento, redes=_redes("192.168.0.226")) as c:
        assert c.get("/v1/biblioteca", headers=cab).status_code == 403
        assert c.post("/v1/parear", json={"codigo": "x"}).status_code == 403
    with _cliente(runtime, pareamento) as c:
        assert c.get("/v1/biblioteca", headers=cab).status_code == 200  # o controle


def test_websocket_pela_rede_publica_e_recusado(runtime, pareamento):
    from starlette.websockets import WebSocketDisconnect

    _, token = _parear(pareamento)
    with (
        _cliente(runtime, pareamento, redes=_redes()) as c,
        pytest.raises(WebSocketDisconnect),
        c.websocket_connect("/v1/eventos", headers={"Authorization": f"Bearer {token}"}) as ws,
    ):
        ws.receive_json()


def test_sem_resposta_do_windows_nada_e_confiavel():
    redes = rede.RedesDaCasa(consulta=lambda: None)
    assert redes.respondeu is None and not redes.confia("192.168.0.226")  # antes de perguntar
    redes.atualizar()
    assert redes.respondeu is False and not redes.confia("192.168.0.226")


def test_rede_que_vira_publica_deixa_de_ser_confiavel():
    """O notebook saiu de casa com o app aberto: a proxima consulta tira a placa."""
    respostas = iter([{"192.168.0.226"}, set()])
    redes = rede.RedesDaCasa(consulta=lambda: next(respostas))
    redes.atualizar()
    assert redes.confia("192.168.0.226") and redes.confia("::ffff:192.168.0.226")
    redes.atualizar()
    assert not redes.confia("192.168.0.226")


def test_nenhuma_rota_da_rede_mexe_em_pasta_ajuste_ou_disco(runtime, pareamento):
    """O celular so ve catalogo. Se alguem acrescentar uma rota dessas aqui um
    dia, este teste e o que obriga a pensar duas vezes."""
    app = criar_app(runtime, pareamento, nome_pc="PC", redes=_redes("testserver"))
    caminhos = [getattr(r, "path", "") for r in app.routes]
    assert "/v1/biblioteca" in caminhos  # o regex abaixo casou com algo real
    proibidos = (
        "ajuste",
        "disco",
        "pasta",
        "varrer",
        "mp3",
        "guard",
        "limpar",
        "pronuncia",
        "celular",
    )
    for c in caminhos:
        assert not any(p in c for p in proibidos), c


def test_biblioteca_pela_rede_nao_leva_caminho(runtime, pareamento, catalogo, livro):
    from aidiobook.library.catalog import Livro

    catalogo.gravar(Livro(book_id=BOOK, caminho=str(livro), titulo="Meu Livro", classe="prosa"))
    _, token = _parear(pareamento)
    with _cliente(runtime, pareamento) as c:
        r = c.get("/v1/biblioteca", headers={"Authorization": f"Bearer {token}"})
    texto = r.text
    assert "Meu Livro" in texto
    assert str(livro.parent) not in texto and "livro.txt" not in texto


def test_erro_com_caminho_nao_sai_pela_rede(runtime, pareamento, monkeypatch):
    monkeypatch.setattr(
        runtime,
        "abrir",
        lambda *_a, **_k: {"ok": False, "erro": r"nao consegui acessar D:\Livros\x.pdf"},
    )
    _, token = _parear(pareamento)
    with _cliente(runtime, pareamento) as c:
        r = c.post(
            "/v1/abrir", json={"book_id": BOOK}, headers={"Authorization": f"Bearer {token}"}
        )
    assert r.json()["erro"] == ERRO_GENERICO


def test_websocket_exige_token_e_ip_da_casa(runtime, pareamento):
    from starlette.websockets import WebSocketDisconnect

    _, token = _parear(pareamento)
    with (
        _cliente(runtime, pareamento) as c,
        pytest.raises(WebSocketDisconnect),
        c.websocket_connect("/v1/eventos") as ws,
    ):
        ws.receive_json()
    with (
        _cliente(runtime, pareamento, client=("8.8.8.8", 1)) as c,
        pytest.raises(WebSocketDisconnect),
        c.websocket_connect("/v1/eventos", headers={"Authorization": f"Bearer {token}"}) as ws,
    ):
        ws.receive_json()


def test_websocket_so_entrega_o_que_e_do_celular(runtime, pareamento):
    disp, token = _parear(pareamento)
    with (
        _cliente(runtime, pareamento) as c,
        c.websocket_connect("/v1/eventos", headers={"Authorization": f"Bearer {token}"}) as ws,
    ):
        assert ws.receive_json()["tipo"] == "status"
        runtime.bus.publicar("erro", msg=r"falhou em D:\Livros")  # fica no PC
        runtime.bus.publicar("controle", para="outro-celular", verbo="pausar")  # nao e dele
        runtime.bus.publicar("controle", para=disp.id, verbo="tocar")
        ev = ws.receive_json()
        ev.pop("ts", None)
        assert ev == {"tipo": "controle", "verbo": "tocar"}


# --------------------------------------------------------------------------- #
#  saida: o audio indo e voltando
# --------------------------------------------------------------------------- #
def _abrir(rt, livro):
    r = rt.abrir_arquivo(livro, book_id=BOOK)
    assert r["ok"], r
    return rt._player


def _eventos(rt):
    """Os eventos publicados daqui em diante, sem o carimbo de tempo."""
    vistos: list[dict] = []
    rt.bus.inscrever(lambda ev: vistos.append({k: v for k, v in ev.items() if k != "ts"}))
    return vistos


def test_ouvir_no_celular_para_o_pc_e_leva_a_posicao(runtime, livro, pareamento):
    player = _abrir(runtime, livro)
    disp, _ = _parear(pareamento)
    meio = player.trilha[5].ord
    player.ir_para_ord(meio)
    r = runtime.ouvir_no_celular(disp)
    assert r["ok"] and r["ord"] == meio
    assert runtime.saida() == {"id": disp.id, "nome": disp.nome, "no_pc": False}
    assert player.estado in (Estado.IDLE, Estado.STOPPED)  # o PC nao toca junto


def test_play_do_pc_com_audio_no_celular_vira_controle_do_celular(runtime, livro, pareamento):
    player = _abrir(runtime, livro)
    disp, _ = _parear(pareamento)
    runtime.ouvir_no_celular(disp)
    runtime.celular_conectou(disp.id)  # o app dele esta aberto
    vistos = _eventos(runtime)
    assert runtime.comando({"verbo": "alternar"})["ok"]
    assert {"tipo": "controle", "para": disp.id, "verbo": "alternar"} in vistos
    assert player.estado in (Estado.IDLE, Estado.STOPPED)


def test_play_do_pc_com_o_app_do_celular_fechado_toca_aqui_e_avisa(runtime, livro, pareamento):
    """Achado no teste real (2026-12-07): app do celular fechado, play no PC,
    nada acontecia. O `controle` nao tinha pra onde ir."""
    player = _abrir(runtime, livro)
    disp, _ = _parear(pareamento, "Poco F8")
    runtime.ouvir_no_celular(disp)
    alvo = player.trilha[4].ord
    runtime.posicao_remota(disp, alvo, False)  # parou ali e fechou o app
    vistos = _eventos(runtime)
    r = runtime.comando({"verbo": "alternar"})
    assert r == {"ok": True, "voltou_pro_pc": True}
    assert runtime.saida()["no_pc"]
    assert not any(v.get("tipo") == "controle" for v in vistos)
    assert {"tipo": "aviso", "msg": "Poco F8 não está conectado. O áudio voltou para este PC."} in vistos
    assert player.agora().pos.sentence_ord == alvo  # de onde o celular parou
    assert player.estado in (Estado.LOADING, Estado.PLAYING)


def test_comando_do_proprio_celular_nao_devolve_o_audio(runtime, livro, pareamento):
    """O canal de eventos pode estar caindo e voltando; quem manda o comando
    e o proprio celular, entao ele esta ali: segue sendo `controle`."""
    _abrir(runtime, livro)
    disp, _ = _parear(pareamento)
    runtime.ouvir_no_celular(disp)
    vistos = _eventos(runtime)
    runtime.comando({"verbo": "alternar"}, origem=disp.id)
    assert not runtime.saida()["no_pc"]
    assert {"tipo": "controle", "para": disp.id, "verbo": "alternar"} in vistos


def test_canal_de_eventos_marca_o_celular_como_conectado(runtime, pareamento):
    disp, token = _parear(pareamento)
    assert not runtime.celular_conectado(disp.id)
    with (
        _cliente(runtime, pareamento) as c,
        c.websocket_connect("/v1/eventos", headers={"Authorization": f"Bearer {token}"}) as ws,
    ):
        assert ws.receive_json()["tipo"] == "status"
        assert runtime.celular_conectado(disp.id)
    for _ in range(50):  # o servidor percebe o fechamento num instante
        if not runtime.celular_conectado(disp.id):
            break
        time.sleep(0.02)
    assert not runtime.celular_conectado(disp.id)


def test_salto_com_audio_no_celular_chega_la_com_o_ord_pronto(runtime, livro, pareamento):
    player = _abrir(runtime, livro)
    disp, _ = _parear(pareamento)
    runtime.ouvir_no_celular(disp)
    vistos = _eventos(runtime)
    runtime.comando({"verbo": "proximo_capitulo"})
    alvo = player.trilha[player.trilha.capitulo_seguinte(0)].ord
    assert {"tipo": "controle", "para": disp.id, "verbo": "ir_para", "ord": alvo} in vistos


def test_posicao_de_quem_nao_e_a_saida_e_recusada(runtime, livro, pareamento):
    player = _abrir(runtime, livro)
    dono, _ = _parear(pareamento, "Poco")
    intruso, _ = _parear(pareamento, "Outro")
    runtime.ouvir_no_celular(dono)
    r = runtime.posicao_remota(intruso, player.trilha[3].ord, True)
    assert not r["ok"]
    assert runtime.audio_remoto(intruso, player.trilha[0].ord)["ok"] is False


def test_celular_ouvindo_marca_capitulo_lido_pela_mesma_regra(runtime, livro, pareamento, catalogo):
    player = _abrir(runtime, livro)
    disp, _ = _parear(pareamento)
    runtime.ouvir_no_celular(disp)
    caps = [i for i, e in enumerate(player.trilha) if e.capitulo == 0]
    for i in [*caps, caps[-1] + 1]:
        assert runtime.posicao_remota(disp, player.trilha[i].ord, True)["ok"]
    assert 0 in catalogo.capitulos_lidos(BOOK)


def test_salto_do_celular_nao_conta_como_leitura(runtime, livro, pareamento, catalogo):
    player = _abrir(runtime, livro)
    disp, _ = _parear(pareamento)
    runtime.ouvir_no_celular(disp)
    runtime.posicao_remota(disp, player.trilha[0].ord, True)
    runtime.posicao_remota(disp, player.trilha[len(player.trilha) - 1].ord, True)
    assert 0 not in catalogo.capitulos_lidos(BOOK)


def test_audio_remoto_e_um_wav_com_a_proxima_frase(runtime, livro, pareamento, monkeypatch):
    player = _abrir(runtime, livro)
    disp, _ = _parear(pareamento)
    runtime.ouvir_no_celular(disp)
    um_segundo = np.full(player.sample_rate, 0.25, dtype=np.float32)
    monkeypatch.setattr(player.prerender, "obter", lambda etapa, urgente=False: um_segundo)
    monkeypatch.setattr(player.prerender, "iniciar", lambda i=0: None)
    etapa = player.trilha[2]
    wav, meta = runtime.audio_remoto(disp, etapa.ord)
    assert meta == {"ord": etapa.ord, "capitulo": etapa.capitulo, "proximo": player.trilha[3].ord}
    with wave.open(io.BytesIO(wav)) as w:
        assert w.getframerate() == player.sample_rate and w.getnchannels() == 1
        # A frase E a pausa dela: sem a pausa o celular emendaria as frases.
        assert w.getnframes() > player.sample_rate


def test_ouvir_aqui_traz_o_audio_de_volta_de_onde_o_celular_estava(runtime, livro, pareamento):
    player = _abrir(runtime, livro)
    disp, _ = _parear(pareamento)
    runtime.ouvir_no_celular(disp)
    alvo = player.trilha[6].ord
    runtime.posicao_remota(disp, alvo, False)  # pausado no celular
    vistos = _eventos(runtime)
    assert runtime.ouvir_aqui()["ok"]
    assert runtime.saida()["no_pc"]
    assert {"tipo": "saida", "id": "", "nome": "", "no_pc": True} in vistos
    assert player.agora().pos.sentence_ord == alvo
    assert player.estado is not Estado.PLAYING  # estava pausado la: nao toca sozinho


def test_revogar_o_celular_que_toca_devolve_o_audio_ao_pc(runtime, livro, pareamento):
    _abrir(runtime, livro)
    disp, _ = _parear(pareamento)
    runtime.ouvir_no_celular(disp)
    runtime.soltar_celular(disp.id)
    assert runtime.saida()["no_pc"]


def test_fechar_o_livro_avisa_o_celular(runtime, livro, pareamento):
    _abrir(runtime, livro)
    disp, _ = _parear(pareamento)
    runtime.ouvir_no_celular(disp)
    vistos = _eventos(runtime)
    runtime.fechar_livro()
    assert any(v.get("tipo") == "saida" and v.get("no_pc") for v in vistos)


# --------------------------------------------------------------------------- #
#  o servidor de verdade, num socket de verdade
# --------------------------------------------------------------------------- #
def test_servidor_real_fala_tls_com_o_certificado_pinado_e_recusa_loopback(runtime, tmp_path):
    """Sobe o HTTPS de verdade. Duas coisas que so um socket real prova:

    1. o certificado servido e o mesmo cuja impressao vai no QR;
    2. o filtro de IP vale no socket: daqui (127.0.0.1) a resposta e 403,
       mesmo sendo esta a propria maquina — e mesmo com `X-Forwarded-For`
       dizendo IP da casa, que o uvicorn por padrao aceitaria de 127.0.0.1
       (auditoria de 2026-12-05).
    """
    from aidiobook.conexao.servidor import ServidorDaRede

    cert = certificado.garantir(tmp_path)
    # A placa (loopback) e "Privada" aqui: o 403 tem que vir do filtro do CLIENTE.
    app = criar_app(runtime, Pareamento(), nome_pc="PC", redes=_redes("127.0.0.1"))
    srv = ServidorDaRede(app, porta=0, cert=cert)
    srv.iniciar()
    try:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE  # o pino abaixo e a verificacao
        with (
            socket.create_connection(("127.0.0.1", srv.porta), timeout=5) as cru,
            ctx.wrap_socket(cru) as s,
        ):
            assert hashlib.sha256(s.getpeercert(binary_form=True)).hexdigest() == cert.impressao
            s.sendall(
                b"GET /v1/biblioteca HTTP/1.1\r\nHost: x\r\n"
                b"X-Forwarded-For: 192.168.0.9\r\nConnection: close\r\n\r\n"
            )
            resposta = b""
            while chunk := s.recv(4096):
                resposta += chunk
        assert resposta.startswith(b"HTTP/1.1 403")
        assert b"\r\nserver:" not in resposta.lower()
        assert json.loads(resposta.split(b"\r\n\r\n", 1)[1]) == {"erro": "so a rede local"}
    finally:
        srv.parar()


def test_servidor_real_confere_a_placa_por_onde_o_pedido_chegou(runtime, tmp_path, monkeypatch):
    """O socket escuta em 0.0.0.0, mas cada conexao tem o IP concreto da placa
    em `scope["server"]` — e e ele que a trava da rede Privada confere. So um
    socket real prova isso. O filtro do cliente e afrouxado pra aceitar
    loopback, pra que o 403/401 dependa SO da placa."""
    from aidiobook.conexao.servidor import ServidorDaRede

    monkeypatch.setattr(rede, "ip_local", lambda ip: ip == "127.0.0.1")
    cert = certificado.garantir(tmp_path)

    def status_por(redes):
        srv = ServidorDaRede(
            criar_app(runtime, Pareamento(), nome_pc="PC", redes=redes), porta=0, cert=cert
        )
        srv.iniciar()
        try:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            with (
                socket.create_connection(("127.0.0.1", srv.porta), timeout=5) as cru,
                ctx.wrap_socket(cru) as s,
            ):
                s.sendall(b"GET /v1/eu HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
                resposta = b""
                while chunk := s.recv(4096):
                    resposta += chunk
            return int(resposta.split(b" ", 2)[1])
        finally:
            srv.parar()

    assert status_por(_redes("127.0.0.1")) == 401  # passou da rede, parou no token
    assert status_por(_redes("192.168.0.226")) == 403  # chegou por placa "Publica"


def test_desligado_por_padrao_e_qr_so_com_ele_ligado(runtime):
    st = runtime.conexao.status()
    assert st["permitido"] is False and st["ligado"] is False
    assert runtime.conexao.novo_qr()["ok"] is False
