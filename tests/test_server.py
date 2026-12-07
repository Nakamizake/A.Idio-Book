"""Testes do servidor local (M6): as travas, os endpoints e o WebSocket.

Tudo headless: `TestClient` do FastAPI + `DispositivoNulo` no lugar do PortAudio,
o mesmo par que o M5 usa. Nada aqui abre porta de verdade nem toca no acervo.

O bloco das travas nao e cerimonia. A primeira versao deste servidor tinha
`LIVRES = ("/", ...)` e `path.startswith(LIVRES)` — o que libera **todo**
caminho, porque todo caminho comeca com `/`. O token existia e nao valia nada;
`/api/biblioteca` respondia o acervo inteiro pra qualquer um que batesse na
porta. Quem pegou foi o smoke test contra o socket real, nao um teste de
unidade. Estes testes existem pra que a proxima vez seja o contrario.
"""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from aidiobook import paths
from aidiobook.library.catalog import Catalogo
from aidiobook.player import audiocache
from aidiobook.player.engine import DispositivoNulo
from aidiobook.ui.runtime import Runtime
from aidiobook.ui.server import criar_app

LIVRO = """Capitulo um

A manha chegou devagar sobre a cidade adormecida. O vento levou o cheiro de chuva.

Ninguem reparou no homem parado na esquina. Ele esperava alguem que talvez nunca viesse.
"""


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    # Os dados do teste ficam em `tmp_path` pela fixture da `conftest.py`, que
    # vale pra suite inteira.
    rt = Runtime(catalogo=Catalogo(":memory:"), dispositivo=DispositivoNulo())
    yield rt
    rt.fechar()


@pytest.fixture
def app(runtime):
    return criar_app(runtime, token="tokendeteste")


# O `TestClient` fala `Host: testserver` por padrao, e a trava de DNS rebinding
# recusa isso com 400 — corretamente. Um navegador na maquina dele manda
# `127.0.0.1:<porta>`, entao e assim que o cliente de teste tem que se anunciar.
BASE = "http://127.0.0.1:8000"

# O `TestClient` manda `Host: testserver` no handshake do WebSocket, IGNORANDO
# o `base_url` (no HTTP ele respeita). Como o `/ws` agora confere o `Host`
# igual as rotas HTTP, todo `websocket_connect` precisa dizer o Host de
# verdade — que e o que um navegador em 127.0.0.1 manda.
HOST_WS = {"Host": "127.0.0.1:8000"}


@pytest.fixture
def cliente(app):
    """Cliente JA autenticado — o cabecalho vai em toda requisicao."""
    with TestClient(app, base_url=BASE, headers={"X-Aidio-Token": "tokendeteste"}) as c:
        yield c


@pytest.fixture
def anonimo(app):
    with TestClient(app, base_url=BASE) as c:
        yield c


@pytest.fixture
def livro(tmp_path):
    p = tmp_path / "livro teste.txt"
    p.write_text(LIVRO, encoding="utf-8")
    return p


# --------------------------------------------------------------------------- #
#  As travas
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "caminho",
    ["/api/status", "/api/biblioteca", "/api/continuar", "/api/capitulos", "/api/medidor"],
)
def test_api_sem_token_e_recusada(anonimo, caminho):
    assert anonimo.get(caminho).status_code == 403


def test_api_com_token_errado_e_recusada(anonimo):
    r = anonimo.get("/api/status", headers={"X-Aidio-Token": "tokendetestf"})
    assert r.status_code == 403


def test_comando_sem_token_e_recusado(anonimo):
    """O POST e o que um site de terceiro consegue disparar sem CORS."""
    r = anonimo.post("/api/comando", json={"verbo": "tocar"})
    assert r.status_code == 403


def test_token_tambem_vale_na_query(anonimo):
    assert anonimo.get("/api/status?t=tokendeteste").status_code == 200


def test_pagina_e_livre(anonimo):
    """A casca nao carrega dado nenhum; ela le o token da URL."""
    assert anonimo.get("/").status_code == 200


def test_host_forasteiro_e_recusado(cliente):
    """DNS rebinding: dominio que resolve pra 127.0.0.1 chega com outro Host."""
    r = cliente.get("/api/status", headers={"Host": "algum.site.exemplo"})
    assert r.status_code == 400


@pytest.mark.parametrize("anfitriao", ["127.0.0.1", "127.0.0.1:8080", "localhost:5000"])
def test_hosts_locais_passam(cliente, anfitriao):
    assert cliente.get("/api/status", headers={"Host": anfitriao}).status_code == 200


def test_host_forasteiro_e_recusado_TAMBEM_no_websocket(cliente):
    """A guarda de `Host` tinha um buraco do tamanho do `/ws`.

    A conferencia era `@app.middleware("http")`, e o `BaseHTTPMiddleware` do
    Starlette so ve escopo `http` — o handshake do WebSocket passava ao largo.
    Ou seja a defesa anti-DNS-rebinding valia pra todas as rotas MENOS pro
    socket, que e justamente por onde vao os comandos do player.

    Com token valido de proposito: o que esta sendo prendido aqui e a segunda
    trava, nao a primeira. Se so o token barrasse, este teste passaria com o
    buraco aberto.
    """
    from starlette.websockets import WebSocketDisconnect

    with (
        pytest.raises(WebSocketDisconnect),
        cliente.websocket_connect("/ws?t=tokendeteste", headers={"Host": "algum.site.exemplo"}),
    ):
        pass


def test_host_local_passa_no_websocket(cliente):
    """Contrapeso: a trava nova nao pode fechar o socket legitimo."""
    with cliente.websocket_connect("/ws?t=tokendeteste", headers={"Host": "127.0.0.1:8080"}) as ws:
        assert ws.receive_json()["tipo"] == "status"


def test_cada_execucao_ganha_token_novo(runtime):
    a, b = criar_app(runtime), criar_app(runtime)
    assert a.state.token != b.state.token
    assert len(a.state.token) >= 16


def test_nao_existe_endpoint_de_caminho_arbitrario(app):
    """`abrir_arquivo` nao pode virar rota: seria ler qualquer arquivo do disco."""
    rotas = " ".join(str(getattr(r, "path", "")) for r in app.routes)
    assert "arquivo" not in rotas
    assert "caminho" not in rotas


# --------------------------------------------------------------------------- #
#  Endpoints
# --------------------------------------------------------------------------- #
def test_status_sem_livro(cliente):
    d = cliente.get("/api/status").json()
    assert d["livro_aberto"] is False
    assert d["velocidades"]


def test_biblioteca_vazia_responde_forma_completa(cliente):
    d = cliente.get("/api/biblioteca").json()
    assert d == {"livros": [], "contagem": {}, "total": 0}


def test_abrir_id_que_nao_existe_nao_derruba(cliente):
    r = cliente.post("/api/abrir", json={"book_id": "nao-existe"})
    assert r.status_code == 200
    assert r.json()["ok"] is False


def test_comando_sem_livro_aberto_responde_erro(cliente):
    assert cliente.post("/api/comando", json={"verbo": "tocar"}).json()["ok"] is False


def test_capitulo_negativo_e_404(cliente):
    assert cliente.get("/api/capitulo/-1").status_code == 404


def test_medidor_tem_os_campos_da_tela_desempenho(cliente):
    d = cliente.get("/api/medidor").json()
    for campo in ("cpu_processo", "cpu_sistema", "ram_mb", "nucleos", "teto_nucleos", "prerender"):
        assert campo in d, campo


def test_livro_aberto_aparece_nos_endpoints(cliente, runtime, livro):
    assert runtime.abrir_arquivo(livro)["ok"] is True

    status = cliente.get("/api/status").json()
    assert status["livro_aberto"] is True
    # A barra do player mostra o capitulo; "% do livro" vai em texto ao lado.
    assert 0 <= status["agora"]["percentual_capitulo"] <= 1
    caps = cliente.get("/api/capitulos").json()["capitulos"]
    assert [c["humano"] for c in caps] == [1]

    frases = cliente.get("/api/capitulo/0").json()["frases"]
    assert frases[0]["texto"] == "Capitulo um"
    # `ord` crescente e sem buraco: e ele que liga o highlight ao <span>.
    assert [f["ord"] for f in frases] == list(range(len(frases)))


def test_inicio_do_capitulo_e_ord_e_nao_indice(cliente, runtime):
    """`inicio_ord` sai do `ord` da frase, nunca do indice na trilha.

    O campo nasceu como `trilha.inicio_do_capitulo()`, que devolve o **indice**.
    Indice e ord sao dois inteiros pequenos e parecidos — no Capelino real,
    indice 3 e ord 6 no mesmo capitulo — entao a troca nao levanta erro nenhum:
    o `ir_para` recebe o indice, trata como ord, e `indice_mais_proximo` leva a
    leitura pra uma frase vizinha plausivel no capitulo errado, em silencio.

    Os dois **coincidem** enquanto nada e pulado, e num .txt de teste nada e
    pulado: um livro de verdade diverge porque blocos `caption` saem da trilha
    e levam os `ord` deles junto. Um fixture de arquivo, portanto, passaria com
    o codigo errado. Por isso a trilha aqui e montada a mao com o deslocamento
    embutido — e o fake expoe `inicio_do_capitulo` devolvendo o indice
    justamente pra que a versao errada tenha o que chamar e falhe.
    """

    class EtapaFalsa:
        def __init__(self, capitulo, ord_):
            self.capitulo, self.ord = capitulo, ord_

    class TrilhaFalsa:
        def __init__(self, etapas):
            self._e = etapas

        def __iter__(self):
            return iter(self._e)

        def inicio_do_capitulo(self, cap):  # a armadilha
            return next(i for i, e in enumerate(self._e) if e.capitulo == cap)

    class CapFalso:
        def __init__(self, idx, title):
            self.idx, self.title = idx, title

    class DocFalso:
        title = "livro com legendas"
        chapters = [CapFalso(0, "Um"), CapFalso(1, "Dois")]

    # Cap. 0 = ords 0,2,4 (1,3,5 sao legendas puladas); cap. 1 comeca no ord 9.
    # Assim o indice do cap. 1 e 3 e o ord dele e 9: nao ha como confundir.
    etapas = [EtapaFalsa(0, 0), EtapaFalsa(0, 2), EtapaFalsa(0, 4), EtapaFalsa(1, 9)]

    class PlayerFalso:
        trilha = TrilhaFalsa(etapas)

    runtime._player, runtime._doc = PlayerFalso(), DocFalso()
    try:
        caps = cliente.get("/api/capitulos").json()["capitulos"]
    finally:
        runtime._player = runtime._doc = None

    assert [c["inicio_ord"] for c in caps] == [0, 9]


def test_comando_desconhecido_nao_derruba(cliente, runtime, livro):
    runtime.abrir_arquivo(livro)
    r = cliente.post("/api/comando", json={"verbo": "voar"}).json()
    assert r["ok"] is False and "voar" in r["erro"]


# --------------------------------------------------------------------------- #
#  Ajustes
# --------------------------------------------------------------------------- #
def test_ajustes_tem_o_que_a_tela_precisa(cliente):
    d = cliente.get("/api/ajustes").json()
    for campo in ("acessibilidade", "leitor", "biblioteca", "velocidade", "catalogo"):
        assert campo in d, campo
    # `quando_aplica` nao e enfeite: sem ele a tela nao sabe dizer quando o
    # ajuste passa a valer, e mudar a voz sem ouvir diferenca fica
    # indistinguivel de defeito.
    assert d["quando_aplica"]["acessibilidade"] == "agora"
    # "remonta" e nao "proximo": voz e ritmo ficam presos no player no instante
    # em que o livro abre, entao salvar REABRE o livro aberto no mesmo ponto. A
    # etiqueta antiga ("vale no proximo livro que voce abrir") era verdadeira e
    # inutil — com um livro aberto ela le como "troque de livro", e foi
    # exatamente isso que o fez pausar, retomar e trocar de capitulo esperando.
    assert d["quando_aplica"]["voz"] == "remonta"
    assert d["quando_aplica"]["leitor"] == "remonta"


def test_salvar_grava_e_recarrega(cliente, runtime):
    r = cliente.post(
        "/api/ajustes", json={"app.yaml": {"acessibilidade": {"tamanho_fonte": 1.4}}}
    ).json()
    assert r["ok"] is True
    assert runtime.cfg.app.acessibilidade.tamanho_fonte == 1.4
    assert cliente.get("/api/ajustes").json()["acessibilidade"]["tamanho_fonte"] == 1.4


def test_salvar_nao_encosta_no_yaml_do_programa(cliente):
    """O YAML instalado e a documentacao de cada campo. `yaml.safe_dump` de
    volta apagaria todo comentario — o parser devolve dados, nao comentarios."""
    from aidiobook.settings import _dir_config_programa

    alvo = _dir_config_programa() / "app.yaml"
    antes = alvo.read_bytes()
    cliente.post("/api/ajustes", json={"app.yaml": {"acessibilidade": {"tema": "escuro"}}})
    assert alvo.read_bytes() == antes
    assert b"#" in antes  # e mesmo um arquivo comentado; o teste vale alguma coisa


def test_salvar_uma_folha_nao_apaga_as_irmas(cliente, runtime):
    """Merge recursivo, nao `update` raso: a tela manda so o que ele mexeu."""
    cliente.post("/api/ajustes", json={"app.yaml": {"leitor": {"pausa_entre_frases_ms": 200}}})
    cliente.post("/api/ajustes", json={"app.yaml": {"leitor": {"pular_legendas": False}}})
    leitor = runtime.cfg.app.leitor
    assert leitor.pausa_entre_frases_ms == 200
    assert leitor.pular_legendas is False
    # E o que ele nunca tocou continua vindo do YAML do programa.
    assert leitor.pausa_entre_paragrafos_ms == 400


@pytest.mark.parametrize("nome", ["../../evil.yaml", "outro.yaml", "app.yml", ""])
def test_arquivo_de_config_desconhecido_e_recusado(cliente, nome):
    """O nome vira componente de caminho — a lista de permitidos e a trava."""
    r = cliente.post("/api/ajustes", json={nome: {"x": 1}}).json()
    assert r["ok"] is False


def test_pronuncias_ida_e_volta(cliente):
    """Gravar tem que mudar o que se LE. O primeiro corte deste codigo escrevia
    na camada do usuario e lia da camada do programa: salvar nao fazia efeito
    nenhum e nada avisava."""
    itens = [{"palavra": "Capelinos", "fala": "Capelinus"}, {"palavra": "  ", "fala": "x"}]
    r = cliente.post("/api/pronuncias", json={"itens": itens}).json()
    assert r["ok"] is True and r["total"] == 1  # a linha em branco nao entra
    de_volta = cliente.get("/api/ajustes").json()["pronuncias"]
    assert de_volta == [{"palavra": "Capelinos", "fala": "Capelinus"}]


def test_pronuncia_apagada_nao_volta(cliente):
    """O arquivo do usuario SUBSTITUI o do programa, nao funde.

    Fundindo, ele nunca conseguiria tirar um exemplo que veio no instalador:
    apagaria "Watson" da tela, salvaria, e "Watson" voltaria na proxima
    abertura. Apagar e metade do uso do dicionario.
    """
    embutidas = {p["palavra"] for p in cliente.get("/api/ajustes").json()["pronuncias"]}
    assert embutidas, "o pronuncias.yaml do programa deveria trazer exemplos"

    cliente.post("/api/pronuncias", json={"itens": [{"palavra": "So esta", "fala": "sóesta"}]})
    agora = {p["palavra"] for p in cliente.get("/api/ajustes").json()["pronuncias"]}
    assert agora == {"So esta"}
    assert not (agora & embutidas)


def test_preparar_livro_fora_do_catalogo_nao_derruba_nada(cliente):
    r = cliente.post("/api/preparar", json={"book_id": "b" * 64}).json()
    assert r["ok"] is False and "catalogo" in r["erro"]


def test_preparar_sem_book_id_e_422(cliente):
    assert cliente.post("/api/preparar", json={}).status_code == 422


def test_andamento_do_preparo_vale_com_a_fila_VAZIA(cliente):
    """A tela chama isto ao abrir. Devolver erro com a fila vazia obrigaria a
    tela a tratar "ainda nao preparei nada" como falha."""
    d = cliente.get("/api/preparar").json()
    assert d["trabalhando"] is False
    assert d["na_fila"] == [] and d["total"] == 0


def test_preparar_um_livro_do_catalogo_entra_na_fila(cliente, runtime, livro):
    """O caminho completo pela API, sem sintetizar nada: com livro aberto o
    preparo fica esperando, que e o estado que da pra observar sem TTS."""
    from aidiobook.library.catalog import Livro

    bid = "c" * 64
    runtime._catalogo.gravar(
        Livro(book_id=bid, caminho=str(livro), titulo="Livro teste", classe="prosa")
    )
    runtime.abrir_arquivo(livro)  # livro aberto => o preparo tem que ceder a vez

    assert cliente.post("/api/preparar", json={"book_id": bid}).json()["ok"] is True
    fim = time.monotonic() + 5.0
    while time.monotonic() < fim:
        d = cliente.get("/api/preparar").json()
        if "esperando" in d["estado"]:
            break
        time.sleep(0.05)
    assert "esperando" in cliente.get("/api/preparar").json()["estado"]

    assert cliente.post("/api/preparar/cancelar", json={"book_id": bid}).json()["ok"] is True


def test_salvar_DUAS_vezes_no_mesmo_arquivo_vale_na_segunda(cliente):
    """Gravar, gravar de novo, e ler o que ficou da SEGUNDA vez.

    Os testes daqui de cima gravavam uma vez so, e por isso nenhum deles pegou
    o `@lru_cache` pelo caminho que congelava a lista no processo vivo: com uma
    gravacao so, a primeira leitura e a unica, e o cache acerta por sorte. No
    app de verdade ele grava, ouve, apaga, grava de novo — e era na segunda que
    o app parava de obedecer (2026-09-27).
    """
    cliente.post("/api/pronuncias", json={"itens": [{"palavra": "padrinho", "fala": "Uatizapi"}]})
    assert [p["palavra"] for p in cliente.get("/api/ajustes").json()["pronuncias"]] == ["padrinho"]

    cliente.post("/api/pronuncias", json={"itens": []})
    assert cliente.get("/api/ajustes").json()["pronuncias"] == []


def test_livro_aberto_usa_a_pronuncia_salva(cliente, runtime, tmp_path):
    """O caminho que importa: `abrir_arquivo` tem que ler o mesmo dicionario que
    a tela mostra — e nao o do programa."""
    cliente.post(
        "/api/pronuncias", json={"itens": [{"palavra": "Capelinos", "fala": "Capelinus"}]}
    )
    assert dict(runtime.pronuncias()) == {"Capelinos": "Capelinus"}

    p = tmp_path / "com nome dificil.txt"
    p.write_text("Capitulo um\n\nOs Capelinos chegaram cedo naquele dia.\n", encoding="utf-8")
    assert runtime.abrir_arquivo(p)["ok"] is True
    # O texto NA TELA continua o do livro: a troca e so no que e falado.
    frases = cliente.get("/api/capitulo/0").json()["frases"]
    assert any("Capelinos" in f["texto"] for f in frases)


def test_varrer_responde_na_hora_e_avisa_pelo_bus(cliente, runtime, tmp_path, monkeypatch):
    """A resposta nao pode esperar o scan: o dele leva ~254 s sobre a rede e
    o navegador desiste muito antes. O andamento vai pelo evento `biblioteca`."""
    acervo = tmp_path / "acervo"
    acervo.mkdir()
    (acervo / "um livro.txt").write_text("Uma frase. " * 400, encoding="utf-8")
    cliente.post("/api/ajustes", json={"app.yaml": {"biblioteca": {"pastas": [str(acervo)]}}})

    vistos = []
    runtime.bus.inscrever(lambda ev: vistos.append(ev) if ev["tipo"] == "biblioteca" else None)

    assert cliente.post("/api/varrer", json={}).json()["ok"] is True
    runtime._varredura.join(timeout=30)

    fases = [e["fase"] for e in vistos]
    assert fases[0] == "comecou" and fases[-1] == "terminou"
    assert cliente.get("/api/biblioteca").json()["total"] == 1


def test_varrer_sem_nenhuma_pasta_configurada_recusa_e_explica(cliente):
    """Ele removeu as pastas, mandou procurar, e o programa "procurou".

    Varrer o conjunto vazio termina dizendo "0 livros analisados, 0 novos" —
    a mesma tela de uma pasta vazia e a mesma de um share fora do ar. Tres
    situacoes diferentes, uma resposta so, nenhuma acao sugerida.
    """
    cliente.post("/api/ajustes", json={"app.yaml": {"biblioteca": {"pastas": []}}})
    r = cliente.post("/api/varrer", json={}).json()
    assert r["ok"] is False
    assert "pasta" in r["erro"].lower()


def test_pasta_inacessivel_chega_a_tela_junto_do_pronto(cliente, runtime, tmp_path):
    """"0 livros analisados" sem dizer que a pasta nao abriu e uma meia-verdade.

    O log ja registrava (foi assim que ele me mandou o `WARNING ... D:\\Livros`),
    mas ele nao le log — a tela dizia "Pronto" e ponto.
    """
    sumida = tmp_path / "share-desligado"
    cliente.post("/api/ajustes", json={"app.yaml": {"biblioteca": {"pastas": [str(sumida)]}}})

    vistos = []
    runtime.bus.inscrever(lambda ev: vistos.append(ev) if ev["tipo"] == "biblioteca" else None)
    assert cliente.post("/api/varrer", json={}).json()["ok"] is True
    runtime._varredura.join(timeout=30)

    fim = [e for e in vistos if e["fase"] == "terminou"]
    assert fim and fim[-1]["inacessiveis"] == [str(sumida)]


def test_varredura_nao_roda_duas_vezes_ao_mesmo_tempo(runtime, monkeypatch):
    """Dois cliques no botao nao podem virar dois scans concorrentes no mesmo
    SQLite."""
    import threading

    solta = threading.Event()
    monkeypatch.setattr(
        "aidiobook.library.scanner.escanear",
        lambda *a, **k: solta.wait(10),
    )
    assert runtime.varrer()["ok"] is True
    try:
        assert runtime.varrer()["ok"] is False
    finally:
        solta.set()
        runtime._varredura.join(timeout=10)


def test_pronuncias_sem_lista_e_422(cliente):
    assert cliente.post("/api/pronuncias", json={"itens": "nao sou lista"}).status_code == 422


# --------------------------------------------------------------------------- #
#  Desempenho e Exportar
# --------------------------------------------------------------------------- #
def test_desempenho_espelha_o_performance_yaml(cliente, runtime):
    d = cliente.get("/api/desempenho").json()
    assert d["inferencia"]["threads"] == runtime.cfg.desempenho.inferencia.threads
    assert d["prerender"]["pausar_se_cpu_acima_de"] == 80
    assert d["nucleos"] >= 1
    assert d["ambiente"]  # uma linha legivel, nunca vazia


def test_exportaveis_sem_nada_no_cache(cliente):
    assert cliente.get("/api/exportaveis").json() == {"livros": [], "livro_aberto": False}


def test_exportaveis_lista_os_capitulos_e_o_que_falta(cliente, runtime, livro):
    runtime.abrir_arquivo(livro)
    _fabricar_mp3(runtime, 0)
    d = cliente.get("/api/exportaveis").json()
    assert d["livro_aberto"] is True
    caps = d["livros"][0]["capitulos"]
    # O capitulo com MP3 vem pronto; os demais vem LISTADOS e nao prontos.
    # Esconder faria o recurso parecer inexistente.
    assert caps[0]["pronto"] is True
    assert all(c["pronto"] is False for c in caps[1:])


def test_exportaveis_funciona_com_a_biblioteca_fora_do_ar(cliente, runtime, livro):
    """O caso que motivou a tela: o HD/pasta de rede dele vive desconectado.

    O MP3 mora no disco local justamente pra sobreviver a isso. A primeira
    versao exigia o livro-fonte ABERTO pra listar qualquer coisa, o que
    invertia o proposito do export.
    """
    runtime.abrir_arquivo(livro)
    _fabricar_mp3(runtime, 0)
    book_id = runtime._book_id
    runtime.fechar_livro()  # some a fonte: nenhum livro aberto

    d = cliente.get("/api/exportaveis").json()
    assert d["livro_aberto"] is False
    assert [lv["book_id"] for lv in d["livros"]] == [book_id]
    assert d["livros"][0]["capitulos"][0]["pronto"] is True

    # E o arquivo continua servivel sem livro aberto.
    assert cliente.get(f"/api/mp3/{book_id}/0").status_code == 200


def test_pasta_de_rede_fora_do_ar_vira_aviso_e_nao_500(runtime, monkeypatch):
    """`Path.is_file()` LEVANTA `WinError 1272` quando o share dele cai — ele so
    engole um conjunto pequeno de erros, e esse nao esta nele. Sem tratar, o
    clique num livro virava 500 em vez de um aviso legivel."""
    from pathlib import Path

    def explode(_self):
        raise OSError(
            1272, "Voce nao pode acessar a pasta compartilhada porque as politicas..."
        )

    monkeypatch.setattr(Path, "is_file", explode)
    r = runtime.abrir_arquivo(r"\\SERVIDOR\Livros\um livro.pdf")
    assert r["ok"] is False
    assert "pasta de rede" in r["erro"] or "HD externo" in r["erro"]


def _fabricar_mp3(runtime, cap: int):
    """Poe um MP3 de mentira no cache, como o pre-render faria ao fechar o cap."""
    mp3 = runtime._player.prerender.cache.mp3(cap)
    mp3.parent.mkdir(parents=True, exist_ok=True)
    mp3.write_bytes(b"\xff\xfb\x90\x00" + b"\x00" * 64)
    return mp3


def test_mp3_aceita_o_token_na_QUERY_e_nao_so_no_cabecalho(anonimo, runtime, livro):
    """O `<a download>` e o `<audio src>` buscam a URL sozinhos, SEM cabecalho.

    Este e o teste que faltava quando os botoes "Baixar" nasceram quebrados: o
    endpoint funcionava com `curl -H`, o `href` na pagina estava certo, e o
    clique dava 403. Conferir o atributo e o endpoint separadamente nao pega —
    so exercitando o caminho que o navegador realmente usa.
    """
    runtime.abrir_arquivo(livro)
    _fabricar_mp3(runtime, 0)
    bid = runtime._book_id

    assert anonimo.get(f"/api/mp3/{bid}/0").status_code == 403  # sem token, nada
    r = anonimo.get(f"/api/mp3/{bid}/0?t=tokendeteste")
    assert r.status_code == 200
    assert r.headers["content-type"] == "audio/mpeg"
    assert r.content.startswith(b"\xff\xfb")


def test_mp3_de_capitulo_inexistente_e_404(cliente, runtime, livro):
    runtime.abrir_arquivo(livro)
    assert cliente.get(f"/api/mp3/{runtime._book_id}/0").status_code == 404


@pytest.mark.parametrize("idx", ["../../etc/passwd", "..%2F..%2Fx", "abc", "1.5", "-1"])
def test_mp3_so_aceita_indice_inteiro(cliente, idx):
    """O unico endpoint que devolve arquivo do disco."""
    bid = "a" * 64
    assert cliente.get(f"/api/mp3/{bid}/{idx}").status_code in (404, 422)


@pytest.mark.parametrize(
    "bid", ["..", "../..", "nao-e-hex", "A" * 64, "a" * 63, "a" * 65, "parse"]
)
def test_mp3_so_aceita_book_id_de_64_hex(cliente, bid):
    """`book_id` vira componente de caminho — a forma e a trava (item 23)."""
    assert cliente.get(f"/api/mp3/{bid}/0").status_code in (404, 422)


def test_mp3_de_livro_que_nao_esta_no_cache_e_404(cliente):
    assert cliente.get(f"/api/mp3/{'b' * 64}/0").status_code == 404


# --------------------------------------------------------------------------- #
#  Janela (o botao X)
# --------------------------------------------------------------------------- #
def test_janela_sem_controle_nao_quebra(cliente):
    """Modo navegador: nao ha janela nativa pra minimizar."""
    r = cliente.post("/api/janela", json={"acao": "continuar"}).json()
    assert r["ok"] is True and r["janela"] is False


def test_janela_acao_invalida_e_422(cliente):
    assert cliente.post("/api/janela", json={"acao": "explodir"}).status_code == 422


def test_janela_chama_o_controle(runtime):
    class ControleFalso:
        def __init__(self):
            self.chamou = []

        def sair(self):
            self.chamou.append("sair")

        def esconder(self):
            self.chamou.append("esconder")

    c = ControleFalso()
    app = criar_app(runtime, token="t", controle=c)
    with TestClient(app, base_url=BASE, headers={"X-Aidio-Token": "t"}) as cli:
        cli.post("/api/janela", json={"acao": "continuar"})
        cli.post("/api/janela", json={"acao": "sair"})
    assert c.chamou == ["esconder", "sair"]


def test_controle_da_janela_respeita_a_preferencia():
    """`perguntar` cancela o fechamento; `sair` deixa fechar; `continuar`
    minimiza e cancela.

    Este teste prendia o TEXTO do script (`"window.App && App.perguntarSaida()"`)
    — e esse texto era justamente o defeito: `app.js` declara `const App`, e
    declaracao lexical global nao vira propriedade do objeto global, entao
    `window.App` era `undefined` e a caixa nunca aparecia. O teste passava
    verde enquanto o X nao funcionava, porque conferia que mandamos o script
    errado, nao que a caixa apareceu.

    Agora prende o que importa: que ALGO foi pedido a pagina. Qual script e
    problema de `tests/test_janela.py`, que confere o `typeof` e proibe o
    `window.App` de voltar.
    """
    from aidiobook.ui.janela import Controle

    class JanelaFalsa:
        def __init__(self):
            self.eventos = []

        def evaluate_js(self, js):
            self.eventos.append(("js", js))
            return True  # "mostrei a caixa" — senao o Controle fecha sozinho

        def minimize(self):
            self.eventos.append(("minimize", None))

        def destroy(self):
            self.eventos.append(("destroy", None))

    for preferencia, deixa_fechar, esperado in [
        ("sair", True, []),
        ("continuar", False, ["minimize"]),
        ("perguntar", False, ["js"]),
    ]:
        j = JanelaFalsa()
        c = Controle(lambda p=preferencia: p)
        c.registrar(j)
        assert c.ao_fechar() is deixa_fechar, preferencia
        # A pergunta agora sai numa thread (a da GUI nao pode bloquear).
        for _ in range(100):
            if [e for e, _ in j.eventos] == esperado:
                break
            time.sleep(0.02)
        assert [e for e, _ in j.eventos] == esperado, preferencia


def test_pagina_morta_deixa_fechar_em_vez_de_travar():
    """Se o `evaluate_js` falhar (pagina nao carregou), a janela nao pode ficar
    presa. A INTENCAO nao mudou; o COMO mudou em 2026-09-25.

    Antes isto devolvia `True` e o pywebview fechava. Nao da mais: `ao_fechar`
    agora CANCELA o fechamento antes de perguntar, porque perguntar na thread
    da GUI trava a janela inteira (ver `tests/test_janela.py`). Quando a
    pergunta falha, o fechamento ja foi cancelado — entao "deixar fechar"
    deixou de ser um valor de retorno e virou fechar de fato.
    """
    from aidiobook.ui.janela import Controle

    class JanelaQuebrada:
        def __init__(self):
            self.destruida = False

        def evaluate_js(self, _js):
            raise RuntimeError("sem pagina")

        def destroy(self):
            self.destruida = True

    j = JanelaQuebrada()
    c = Controle(lambda: "perguntar")
    c.registrar(j)
    assert c.ao_fechar() is False
    for _ in range(100):
        if j.destruida:
            break
        time.sleep(0.02)
    assert j.destruida, "a pagina morreu e o X ficou inerte"


# --------------------------------------------------------------------------- #
#  WebSocket
# --------------------------------------------------------------------------- #
def test_ws_sem_token_e_fechado(anonimo):
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect), anonimo.websocket_connect("/ws", headers=HOST_WS) as ws:
        ws.receive_json()


def test_ws_manda_o_retrato_antes_de_qualquer_evento(cliente):
    """Sem isto a tela fica vazia ate a proxima mudanca — e com o player
    pausado a proxima mudanca nao vem."""
    with cliente.websocket_connect("/ws?t=tokendeteste", headers=HOST_WS) as ws:
        primeiro = ws.receive_json()
    assert primeiro["tipo"] == "status"
    assert "velocidades" in primeiro


def test_ws_entrega_evento_publicado_no_bus(cliente, runtime):
    with cliente.websocket_connect("/ws?t=tokendeteste", headers=HOST_WS) as ws:
        ws.receive_json()  # o retrato
        runtime.bus.publicar("aviso", msg="ola")
        ev = ws.receive_json()
    assert ev["tipo"] == "aviso" and ev["msg"] == "ola"


def test_ws_aceita_comando_e_ecoa_quando_pedido(cliente, runtime, livro):
    runtime.abrir_arquivo(livro)
    with cliente.websocket_connect("/ws?t=tokendeteste", headers=HOST_WS) as ws:
        ws.receive_json()
        ws.send_json({"verbo": "voar", "eco": True})
        while (ev := ws.receive_json())["tipo"] != "resposta":
            pass
    assert ev["ok"] is False


def test_o_eco_identifica_A_QUAL_comando_a_resposta_pertence(cliente, runtime, livro):
    """Sem `eco` de volta, a pagina so podia supor — e supunha sucesso.

    Era o que fazia "Marcar aqui" responder "Marcado." com o livro fechado, e o
    que deixava qualquer botao sem efeito sem ter como se explicar.
    """
    runtime.abrir_arquivo(livro)
    with cliente.websocket_connect("/ws?t=tokendeteste", headers=HOST_WS) as ws:
        ws.receive_json()
        ws.send_json({"verbo": "voar", "eco": "7"})
        while (ev := ws.receive_json())["tipo"] != "resposta":
            pass
    assert ev["eco"] == "7"
    assert ev["ok"] is False
    assert ev["erro"], "a resposta tem que dizer o motivo, nao so que falhou"


def test_comando_sem_livro_aberto_responde_o_motivo(cliente, runtime):
    with cliente.websocket_connect("/ws?t=tokendeteste", headers=HOST_WS) as ws:
        ws.receive_json()
        ws.send_json({"verbo": "marcar", "eco": "1"})
        while (ev := ws.receive_json())["tipo"] != "resposta":
            pass
    assert ev["ok"] is False
    assert "livro" in ev["erro"]


def test_ws_desconectado_cancela_a_inscricao(cliente, runtime):
    """Assinante orfao vira vazamento: 10 reaberturas de aba = 10 callbacks
    rodando na thread do vigia pra sempre."""
    antes = runtime.bus.n_assinantes
    with cliente.websocket_connect("/ws?t=tokendeteste", headers=HOST_WS) as ws:
        ws.receive_json()
        assert runtime.bus.n_assinantes == antes + 1
    assert runtime.bus.n_assinantes == antes


# --------------------------------------------------------------------------- #
#  Espaco em disco (2026-08-28)
#
#  Ele: "outro medo q eu tenho e o programa ficar grande dms em HD, ou sair
#  espalhando arquivo pelo pc todo. Ter esse controle seria bacana."
#
#  As duas coisas ja eram verdade no codigo — `paths.py` concentra tudo e a
#  poda existe desde o M5 — mas a poda so rodava no fim do `render` da linha de
#  comando. Pela janela, que e o unico jeito que ele vai usar, o cache crescia
#  sem teto. Estes testes cobrem as duas metades: o teto valendo, e o que ele
#  guardou ficando de fora dele.
# --------------------------------------------------------------------------- #
def test_disco_lista_as_pastas_com_tamanho_e_caminho(cliente):
    d = cliente.get("/api/disco").json()
    chaves = {p["chave"] for p in d["pastas"]}
    assert {"cache_audio", "export", "cache_parse", "logs", "config"} <= chaves
    assert d["limite_gb"] > 0
    for p in d["pastas"]:
        # O caminho escrito na tela e o que torna a promessa conferivel por ele,
        # sem ler codigo: tudo mora sob a mesma raiz.
        assert p["caminho"].startswith(d["raiz"])


def test_a_tela_diz_que_os_dados_ficam_JUNTO_DO_PROGRAMA(cliente, tmp_path, monkeypatch):
    """O pedido de 2026-09-27 chegando ate onde ele consegue ver.

    Sem esta linha na tela, "os dados estao na pasta do programa" continuaria
    sendo uma promessa que so o codigo conhece — que e exatamente a critica
    que gerou a tela de espaco em disco.
    """
    programa = tmp_path / "programa"
    programa.mkdir()
    monkeypatch.delenv(paths.ENV_DADOS, raising=False)
    monkeypatch.setattr(paths, "raiz_instalacao", lambda: programa)
    monkeypatch.setattr(paths, "congelado", lambda: True)

    d = cliente.get("/api/disco").json()

    assert d["junto_do_programa"] is True
    assert d["raiz"] == str(programa / paths.PASTA_DADOS)


def test_instalacao_READ_ONLY_a_tela_admite_e_explica(cliente, tmp_path, monkeypatch):
    """Caiu no perfil: a tela tem que dizer que foi o Windows, nao o programa."""
    bloqueada = tmp_path / "programa.exe"
    bloqueada.write_bytes(b"")
    monkeypatch.delenv(paths.ENV_DADOS, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "perfil"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "perfil"))
    monkeypatch.setattr(paths, "raiz_instalacao", lambda: bloqueada)
    monkeypatch.setattr(paths, "congelado", lambda: True)

    d = cliente.get("/api/disco").json()

    assert d["junto_do_programa"] is False
    assert d["queria_junto"] is True  # e o que faz a tela explicar o porque


def test_disco_pede_token(anonimo):
    assert anonimo.get("/api/disco").status_code == 403


@pytest.mark.parametrize("chave", ["cache_parse", "export", "config"])
def test_limpar_recusa_pasta_que_nao_volta(cliente, chave):
    """`cache/parse` PARECE cache e para livro OCRado e a unica copia do texto;
    `export/` e literalmente o que ele mandou guardar. Um `chave` errado vindo
    da rede nao pode apagar nenhum dos dois."""
    d = cliente.post("/api/disco/limpar", json={"chave": chave}).json()
    assert d["ok"] is False


def test_limpar_recusa_chave_desconhecida(cliente):
    assert cliente.post("/api/disco/limpar", json={"chave": "../../Windows"}).json()["ok"] is False


def test_limpar_esvazia_o_cache_de_audio(cliente, runtime, livro):
    runtime.abrir_arquivo(livro)
    _fabricar_mp3(runtime, 0)
    runtime.fechar_livro()

    assert cliente.get("/api/disco").json()["pastas"][0]["bytes"] > 0
    assert cliente.post("/api/disco/limpar", json={"chave": "cache_audio"}).json()["ok"] is True
    assert cliente.get("/api/exportaveis").json()["livros"] == []


def test_abrir_pasta_recusa_o_que_nao_e_nosso(cliente):
    assert cliente.post("/api/abrir_pasta", json={"chave": "C:/Windows"}).json()["ok"] is False


def test_abrir_pasta_de_fora_dos_dados_do_app_e_recusado(tmp_path):
    """A trava mora no modulo, nao so na lista de chaves — quem chamar direto
    com um caminho de fora tambem nao passa."""
    from aidiobook.ui.sistema import abrir_pasta

    assert abrir_pasta(tmp_path / "qualquer") is False


def test_a_poda_roda_com_o_app_ABERTO(runtime, livro, monkeypatch):
    """O buraco que este trabalho fechou.

    `podar()` existia desde o M5 e o unico chamador era o fim do `render` da
    CLI. Pela janela nada nunca podava: cada capitulo ouvido somava ~45 MB de
    MP3 e ~370 MB de PCM, pra sempre.

    Quem tem que chamar e o VIGIA, entao e ele que este teste exercita — nao
    `_podar_se_precisar()` na mao. Chamar o metodo direto provaria que o metodo
    funciona e nao que alguem o chama, que era exatamente o defeito.
    """
    chamadas = []
    monkeypatch.setattr(
        "aidiobook.player.audiocache.podar",
        lambda limite, **_: chamadas.append(limite) or audiocache.Poda(),
    )

    runtime.abrir_arquivo(livro)  # e isto que liga o vigia
    for _ in range(200):
        if chamadas:
            break
        time.sleep(0.01)
    assert chamadas == [runtime.cfg.desempenho.cache.limite_gb]

    # E nao repete a cada volta de 0,25 s: o disco enche em horas, e um `rglob`
    # por volta seria disco a toa durante 10 h de livro.
    time.sleep(0.6)
    assert len(chamadas) == 1


# --------------------------------------------------------------------------- #
#  Guardar para ouvir depois
# --------------------------------------------------------------------------- #
def test_guardar_tira_o_capitulo_do_alcance_da_poda(cliente, runtime, livro):
    runtime.abrir_arquivo(livro)
    _fabricar_mp3(runtime, 0)
    bid = runtime._book_id

    assert cliente.post("/api/guardar", json={"book_id": bid, "idx": 0}).json()["ok"] is True
    d = cliente.get("/api/guardados").json()
    assert [lv["book_id"] for lv in d["livros"]] == [bid]

    # Teto zero: a poda leva tudo que ela alcanca.
    audiocache.podar(0)
    assert cliente.get("/api/guardados").json()["livros"][0]["capitulos"][0]["idx"] == 0


def test_previa_continua_tocando_depois_que_a_poda_levou_o_cache(cliente, runtime, livro):
    """Guardar e depois estourar o teto nao pode fazer o app perder a previa de
    um arquivo que ele AINDA TEM no disco — seria o programa nao achar o proprio
    arquivo. Por isso `/api/mp3` cai no guardado quando o cache nao tem mais."""
    runtime.abrir_arquivo(livro)
    _fabricar_mp3(runtime, 0)
    bid = runtime._book_id
    cliente.post("/api/guardar", json={"book_id": bid, "idx": 0})
    runtime.fechar_livro()

    audiocache.podar(0)
    assert cliente.get("/api/exportaveis").json()["livros"] == []  # cache vazio
    r = cliente.get(f"/api/mp3/{bid}/0")
    assert r.status_code == 200
    assert r.headers["content-type"] == "audio/mpeg"


def test_exportaveis_marca_o_que_ja_esta_guardado(cliente, runtime, livro):
    """Sem isto o botao "Guardar" continuaria oferecido pra quem ja guardou, e
    clicar de novo so copiaria o mesmo arquivo por cima."""
    runtime.abrir_arquivo(livro)
    _fabricar_mp3(runtime, 0)
    bid = runtime._book_id

    assert cliente.get("/api/exportaveis").json()["livros"][0]["capitulos"][0]["guardado"] is False
    cliente.post("/api/guardar", json={"book_id": bid, "idx": 0})
    assert cliente.get("/api/exportaveis").json()["livros"][0]["capitulos"][0]["guardado"] is True


def test_guardar_capitulo_sem_mp3_avisa_em_vez_de_500(cliente, runtime, livro):
    runtime.abrir_arquivo(livro)
    d = cliente.post("/api/guardar", json={"book_id": runtime._book_id, "idx": 0}).json()
    assert d["ok"] is False
    assert "MP3" in d["erro"]


def test_guardar_com_idx_que_nao_e_numero_nao_explode(cliente, runtime, livro):
    """O JSON vem da rede e pode trazer qualquer coisa no lugar do inteiro."""
    runtime.abrir_arquivo(livro)
    d = cliente.post("/api/guardar", json={"book_id": runtime._book_id, "idx": "../.."}).json()
    assert d["ok"] is False


def test_apagar_guardado(cliente, runtime, livro):
    runtime.abrir_arquivo(livro)
    _fabricar_mp3(runtime, 0)
    bid = runtime._book_id
    cliente.post("/api/guardar", json={"book_id": bid, "idx": 0})

    assert cliente.post("/api/guardado/apagar", json={"book_id": bid, "idx": 0}).json()["ok"]
    assert cliente.get("/api/guardados").json()["livros"] == []


def test_arquivos_da_interface_mandam_revalidar(cliente):
    """Sem `Cache-Control`, o navegador decide sozinho reusar o JS antigo.

    Aconteceu no desenvolvimento: o `app.js` novo estava no servidor e a aba
    continuou rodando o velho por varias recargas. Depois do M9 isso vira "o
    instalador atualizou e ele continua vendo a versao anterior", que nao tem
    conserto por telefone com alguem que nao e tecnico.
    """
    for caminho in ("/", "/static/app.js", "/static/app.css"):
        r = cliente.get(caminho)
        assert r.status_code == 200, caminho
        assert r.headers.get("cache-control") == "no-cache", caminho


def test_o_mp3_nao_leva_no_cache(cliente, runtime, livro):
    """Dezenas de MB por capitulo: revalidar cada um seria disco a toa."""
    runtime.abrir_arquivo(livro)
    _fabricar_mp3(runtime, 0)
    r = cliente.get(f"/api/mp3/{runtime._book_id}/0")
    assert r.status_code == 200
    assert "cache-control" not in {k.lower() for k in r.headers}


# --------------------------------------------------------------------------- #
#  Ajuste de voz e de ritmo no livro que ele esta ouvindo (2026-09-25)
#
#  Ele: "eu tentei alterar as opcoes de voz e tudo mais, tempo de pausa, mas ao
#  salvar, a leitura continuou igual, msm dps de pausar e voltar, trocar de
#  capitulo, etc, ele n alterou as configs".
#
#  E era verdade: nem pausar, nem retomar, nem trocar de capitulo remontam a
#  `Trilha` ou o `Sintetizador`, que e onde essas duas coisas moram.
# --------------------------------------------------------------------------- #
def test_mudar_a_pausa_vale_no_livro_ABERTO(cliente, runtime, livro):
    runtime.abrir_arquivo(livro)
    antes = [e.pausa_ms for e in runtime._player.trilha]
    assert antes, "o livro de teste tem que ter frases"

    r = cliente.post(
        "/api/ajustes",
        json={"app.yaml": {"leitor": {"pausa_entre_frases_ms": 1234}}},
    ).json()
    assert r["ok"] is True
    assert r["remontou"] is True, "salvar tem que reabrir o livro aberto"

    depois = [e.pausa_ms for e in runtime._player.trilha]
    assert 1234 in depois, f"o ritmo novo nao chegou na trilha: {set(depois)}"


def test_a_remontagem_nao_perde_o_lugar(cliente, runtime, livro):
    """Reabrir e a parte facil; voltar pro mesmo ponto e o que torna isso usavel.

    Se o ajuste jogasse ele pro comeco do livro, "mudar a pausa" custaria
    reencontrar onde estava num livro de 10 h — e ele mexeria uma vez so.
    """
    runtime.abrir_arquivo(livro)
    alvo = runtime._player.trilha[2].ord
    runtime._player.ir_para_ord(alvo)

    cliente.post("/api/ajustes", json={"app.yaml": {"leitor": {"pausa_entre_frases_ms": 300}}})
    assert runtime._player.agora().pos.sentence_ord == alvo


def test_ajuste_que_NAO_mexe_no_player_nao_remonta_nada(cliente, runtime, livro):
    """O contrapeso: remontar por qualquer ajuste cortaria a leitura no meio.

    Tamanho de fonte e alto contraste sao CSS. Reabrir o livro por causa deles
    faria o audio engasgar cada vez que ele mexesse no tamanho do texto.
    """
    runtime.abrir_arquivo(livro)
    r = cliente.post(
        "/api/ajustes", json={"app.yaml": {"acessibilidade": {"tamanho_fonte": 1.4}}}
    ).json()
    assert r["remontou"] is False


def test_sem_livro_aberto_o_ajuste_de_voz_nao_tenta_remontar(cliente, runtime):
    r = cliente.post(
        "/api/ajustes",
        json={"voice.yaml": {"por_idioma": {"pt": {"engine": "kokoro", "voz": "pm_alex"}}}},
    ).json()
    assert r["ok"] is True
    assert r["remontou"] is False

def test_a_retomada_vale_no_player_VIVO_sem_remontar(cliente, runtime, livro):
    """O ajuste pedido em 2026-10-03, prendido na ligacao e nao na peca.

    Duas coisas de uma vez, e as duas tem que valer:

    1. **Vale agora.** O player le a politica no instante do `retomar()`, e
       `salvar_ajustes` empurra o valor novo pro player aberto. Sem o empurrao,
       o player ficaria com a politica de quando o livro abriu e a tela diria
       "Salvo." — a licao 49 ("vale no proximo livro" era verdade e era inutil").
    2. **NAO remonta.** Por isso a `Retomada` nao mora em `leitor`: qualquer
       chave de `leitor` reabre o livro, e trocar como o pause se comporta nao
       pode cortar o audio dele.

    Um teste que so chamasse `player.ajustar_retomada()` passaria com o
    `salvar_ajustes` ignorando o campo — e esse era o defeito possivel aqui
    (licao 74).
    """
    runtime.abrir_arquivo(livro)
    assert runtime._player._retomada.modo == "depois_de", "o padrao mudou sem aviso"

    r = cliente.post(
        "/api/ajustes",
        json={"app.yaml": {"retomada": {"modo": "reiniciar", "apos_s": 15}}},
    ).json()

    assert r["ok"] is True
    assert r["remontou"] is False, "trocar a retomada nao pode reabrir o livro"
    vivo = runtime._player._retomada
    assert (vivo.modo, vivo.apos_s) == ("reiniciar", 15), (
        f"o player aberto ficou com a politica velha: {vivo}"
    )


def test_a_tela_recebe_as_opcoes_de_retomada(cliente):
    """Sem as listas, a tela nao tem o que oferecer — e um `<select>` vazio
    parece defeito, nao ausencia de opcao."""
    d = cliente.get("/api/ajustes").json()
    assert d["retomada"]["modo"] in d["modos_retomada"]
    assert d["retomada"]["apos_s"] in d["retomada_apos_s"]
    assert set(d["modos_retomada"]) == {"continuar", "depois_de", "reiniciar"}
    # "agora" e nao "remonta": e a diferenca entre o audio continuar e cortar.
    assert d["quando_aplica"]["retomada"] == "agora"

