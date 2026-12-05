"""Verificar atualizacoes (1.5.0): a unica saida pra internet, e as travas dela.

Nenhum teste aqui fala com a internet: a consulta e trocada por uma funcao
ou por um `HTTPSConnection` de mentira. Cada regra do cabecalho de
`aidiobook/atualizacao.py` tem um teste que a faz RECUSAR alguma coisa.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from aidiobook import __version__, atualizacao
from aidiobook.atualizacao import (
    PAGINA,
    Atualizacao,
    ErroDeConsulta,
    pagina_da_versao,
    tupla,
    versao_da_resposta,
)
from aidiobook.library.catalog import Catalogo
from aidiobook.player.engine import DispositivoNulo
from aidiobook.ui.runtime import Runtime


@pytest.fixture
def runtime():
    rt = Runtime(catalogo=Catalogo(":memory:"), dispositivo=DispositivoNulo())
    yield rt
    rt.fechar()


def _mais_um(versao: str = __version__) -> str:
    a, b, c = tupla(versao)
    return f"{a}.{b}.{c + 1}"


def _avisos(runtime) -> list[dict]:
    vistos: list[dict] = []
    runtime.bus.inscrever(lambda ev: vistos.append(ev) if ev.get("tipo") == "aviso" else None)
    return vistos


# --------------------------------------------------------------------------- #
#  desligado = nada sai
# --------------------------------------------------------------------------- #
def test_desligado_por_padrao_e_desligado_nao_consulta(runtime):
    chamadas = []
    att = Atualizacao(runtime, consulta=lambda: chamadas.append(1) or "9.9.9")
    assert att.status()["permitido"] is False
    assert att.verificar()["ok"] is False
    att.iniciar_se_permitido()
    assert chamadas == []  # nem por clique direto, nem na abertura do app


def test_rota_de_verificar_recusa_com_a_opcao_desligada(runtime, monkeypatch):
    from aidiobook.ui.server import criar_app

    chamadas = []
    monkeypatch.setattr(atualizacao, "consultar", lambda: chamadas.append(1) or "9.9.9")
    app = criar_app(runtime, token="t")
    with TestClient(app, base_url="http://127.0.0.1", headers={"X-Aidio-Token": "t"}) as c:
        r = c.post("/api/atualizacao/verificar", json={})
    assert r.status_code == 200
    assert r.json()["ok"] is False and chamadas == []


# --------------------------------------------------------------------------- #
#  ligado
# --------------------------------------------------------------------------- #
def test_versao_nova_aparece_e_avisa_uma_vez_so(runtime):
    nova = _mais_um()
    att = Atualizacao(runtime, consulta=lambda: nova)
    avisos = _avisos(runtime)  # antes de ligar: ligar ja consulta em segundo plano
    att.permitir(True)
    assert att.verificar()["nova"] == nova
    att.verificar()
    assert len(avisos) == 1 and nova in avisos[0]["msg"]


def test_mesma_versao_ou_mais_velha_nao_e_novidade(runtime):
    for publicada in (__version__, "0.0.1"):
        att = Atualizacao(runtime, consulta=lambda p=publicada: p)
        att.permitir(True)
        assert att.verificar()["nova"] == ""


def test_sem_internet_vira_mensagem_e_nao_derruba_nada(runtime):
    def falha() -> str:
        raise ErroDeConsulta("nao consegui falar com o GitHub (sem rede)")

    att = Atualizacao(runtime, consulta=falha)
    att.permitir(True)
    r = att.verificar()
    assert r["ok"] is False and "GitHub" in att.status()["erro"]


def test_desligar_esquece_o_que_sabia(runtime):
    att = Atualizacao(runtime, consulta=lambda: _mais_um())
    att.permitir(True)
    att.verificar()
    att.permitir(False)
    assert att.status()["nova"] == "" and runtime.cfg.app.atualizacao.verificar is False


# --------------------------------------------------------------------------- #
#  da resposta, so o numero
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "tag", ["latest", "v1.5", "1.5.0-beta", "v1.5.0<script>", "v1.5.0/../../x", "", "v99999.0.0"]
)
def test_tag_que_nao_e_numero_de_versao_e_recusada(tag):
    with pytest.raises(ErroDeConsulta):
        versao_da_resposta({"tag_name": tag})


def test_resposta_que_nao_e_objeto_e_recusada():
    with pytest.raises(ErroDeConsulta):
        versao_da_resposta(["v1.5.0"])


def test_a_pagina_aberta_e_montada_aqui_e_nunca_vem_da_rede(runtime, monkeypatch):
    """O JSON do GitHub traz `html_url`; o app ignora. So o numero validado
    entra na URL, que sempre comeca na pagina de releases do projeto."""
    assert pagina_da_versao("v1.5.1") == f"{PAGINA}/tag/v1.5.1"
    assert pagina_da_versao("https://exemplo.invalid/x") == PAGINA
    abertas = []
    monkeypatch.setattr(atualizacao.webbrowser, "open", abertas.append)
    nova = _mais_um()
    att = Atualizacao(runtime, consulta=lambda: nova)
    att.permitir(True)
    att.verificar()
    att.abrir_pagina()
    assert abertas == [f"{PAGINA}/tag/v{nova}"]


# --------------------------------------------------------------------------- #
#  o pedido HTTP em si, com uma conexao de mentira
# --------------------------------------------------------------------------- #
class _Resposta:
    def __init__(self, status: int, corpo: bytes) -> None:
        self.status, self._corpo = status, corpo

    def read(self, n: int = -1) -> bytes:
        return self._corpo if n < 0 else self._corpo[:n]


class _Conexao:
    pedidos: list = []
    resposta = _Resposta(200, b"{}")

    def __init__(self, host, *, timeout, context) -> None:
        _Conexao.pedidos.append({"host": host, "timeout": timeout, "context": context})

    def request(self, metodo, caminho, headers) -> None:
        _Conexao.pedidos[-1].update(metodo=metodo, caminho=caminho, headers=headers)

    def getresponse(self) -> _Resposta:
        return _Conexao.resposta

    def close(self) -> None:
        pass


@pytest.fixture
def conexao_falsa(monkeypatch):
    _Conexao.pedidos = []
    monkeypatch.setattr(atualizacao.http.client, "HTTPSConnection", _Conexao)
    return _Conexao


def test_o_pedido_e_um_get_fixo_com_tls_verificado_e_sem_nada_do_usuario(conexao_falsa):
    conexao_falsa.resposta = _Resposta(200, json.dumps({"tag_name": "v7.8.9"}).encode())
    assert atualizacao.consultar() == "7.8.9"
    (pedido,) = conexao_falsa.pedidos
    assert pedido["host"] == "api.github.com" and pedido["metodo"] == "GET"
    assert pedido["caminho"] == "/repos/Nakamizake/A.Idio-Book/releases/latest"
    assert set(pedido["headers"]) == {"User-Agent", "Accept"}
    assert pedido["headers"]["User-Agent"] == f"A.Idio-Book/{__version__}"
    ctx = pedido["context"]
    assert ctx.check_hostname is True and ctx.verify_mode.name == "CERT_REQUIRED"


def test_resposta_de_erro_ou_grande_demais_e_recusada(conexao_falsa):
    conexao_falsa.resposta = _Resposta(404, b"{}")
    with pytest.raises(ErroDeConsulta):
        atualizacao.consultar()
    conexao_falsa.resposta = _Resposta(200, b" " * (atualizacao.MAX_RESPOSTA + 10))
    with pytest.raises(ErroDeConsulta):
        atualizacao.consultar()
