"""Onde ele parou e o que ele ja leu (pedido dele, 2026-10-25).

O usuario trocou de livro pra mostrar um defeito e depois nao sabia mais onde
estava. A investigacao achou tres defeitos empilhados, e cada um tem teste
aqui:

1. abrir montava o player na frase 0 — o Tocar comecava do inicio;
2. o vigia grava a posicao tocando ou nao, entao abrir o livro A, ir ao B e
   voltar regravava o A NA FRASE 0;
3. a tela abria sempre o capitulo 1 e tentava destacar uma frase de outro.

Os testes de "capitulo lido" nao tocam audio: simulam o que o vigia VE (o
retrato `agora()` do player). Tocar tres capitulos de verdade custaria minutos
por teste e nao provaria nada a mais — o que esta em jogo e a regra de quem
observa, nao a sintese.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from aidiobook.library.catalog import Catalogo, Livro, Progresso
from aidiobook.player.engine import DispositivoNulo, Estado
from aidiobook.ui.runtime import SALTO_NATURAL, Runtime, pasta_na_biblioteca
from aidiobook.ui.server import criar_app

CAPITULOS = ("um", "dois", "três")
TEXTO = "\n\n".join(
    f"Capítulo {n}\n\n" + " ".join(f"Esta é a frase {k} do capítulo {n}." for k in range(1, 5))
    for n in CAPITULOS
)
BOOK = "livro-de-teste"


@pytest.fixture
def catalogo():
    c = Catalogo(":memory:")
    yield c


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


def _abrir(rt, livro):
    r = rt.abrir_arquivo(livro, book_id=BOOK)
    assert r["ok"], r
    return rt._player


def _etapas(player):
    return list(player.trilha)


def _frase_do_capitulo(player, cap: int, n: int = 2):
    """A n-esima etapa do capitulo `cap` (0-based)."""
    return [e for e in player.trilha if e.capitulo == cap][n]


def _fingir(player, monkeypatch, indice: int, estado: Estado, ouvidos: float = 0.0):
    """Faz `player.agora()` dizer que o alto-falante esta em `indice`."""
    original = type(player).agora
    etapa = player.trilha[indice]

    def agora(self):
        a = original(self)
        return dataclasses.replace(
            a, estado=estado, indice=indice, pos=etapa.pos, texto=etapa.frase.text,
            capitulo=etapa.capitulo, segundos_ouvidos=ouvidos,
        )

    monkeypatch.setattr(player, "agora", agora.__get__(player))


def _salvar(catalogo, etapa, *, ord_=None, texto=None, ouvidos=0.0):
    catalogo.salvar_progresso(
        Progresso(
            book_id=BOOK,
            capitulo_idx=etapa.capitulo,
            frase_ord=etapa.ord if ord_ is None else ord_,
            frase_texto=etapa.frase.text if texto is None else texto,
            ouvidos_s=ouvidos,
        )
    )


# --------------------------------------------------------------------------- #
#  Retomar
# --------------------------------------------------------------------------- #
def test_abrir_poe_o_player_onde_ele_parou(runtime, catalogo, livro):
    alvo = _frase_do_capitulo(_abrir(runtime, livro), 1)
    runtime.fechar_livro()
    _salvar(catalogo, alvo)

    player = _abrir(runtime, livro)
    assert player.agora().pos.sentence_ord == alvo.ord
    leitura = runtime.leitura()
    # O capitulo que a tela vai ABRIR — antes era sempre o 0.
    assert leitura["capitulo"] == 1
    assert leitura["ord"] == alvo.ord
    assert leitura["retomado"] is True


def test_abrir_sem_ouvir_nao_regrava_o_progresso(runtime, catalogo, livro):
    # O defeito que ele viu: abrir o livro A, ir ao B e voltar.
    alvo = _frase_do_capitulo(_abrir(runtime, livro), 2)
    runtime.fechar_livro()
    _salvar(catalogo, alvo, ouvidos=600.0)

    _abrir(runtime, livro)
    runtime.fechar_livro()  # trocar de livro FORCA a gravacao

    p = catalogo.progresso(BOOK)
    assert p is not None
    assert p.frase_ord == alvo.ord
    assert p.ouvidos_s == pytest.approx(600.0)


def test_abrir_livro_nunca_lido_nao_o_poe_em_continuar(runtime, catalogo, livro):
    _abrir(runtime, livro)
    runtime._salvar_progresso(runtime._player, forcar=True)
    runtime.fechar_livro()
    assert catalogo.progresso(BOOK) is None
    assert runtime.leitura() == {"livro_aberto": False}


def test_retoma_pelo_texto_quando_o_ord_nao_vale_mais(runtime, catalogo, livro):
    # O parser mudou e os `ord` andaram: o texto salvo junto e o resgate.
    alvo = _frase_do_capitulo(_abrir(runtime, livro), 2, n=3)
    runtime.fechar_livro()
    _salvar(catalogo, alvo, ord_=1)

    player = _abrir(runtime, livro)
    assert player.agora().pos.sentence_ord == alvo.ord


def test_ord_sem_texto_que_bata_cai_no_vizinho_mais_proximo(runtime, catalogo, livro):
    alvo = _frase_do_capitulo(_abrir(runtime, livro), 1, n=1)
    runtime.fechar_livro()
    _salvar(catalogo, alvo, texto="uma frase que nao existe mais no livro")

    player = _abrir(runtime, livro)
    assert player.agora().pos.sentence_ord == alvo.ord


def test_minutos_ouvidos_acumulam_entre_sessoes(runtime, catalogo, livro, monkeypatch):
    player = _abrir(runtime, livro)
    inicio = player.agora().indice
    runtime.fechar_livro()
    _salvar(catalogo, player.trilha[inicio], ouvidos=100.0)

    player = _abrir(runtime, livro)
    _fingir(player, monkeypatch, 1, Estado.PLAYING, ouvidos=30.0)
    runtime._salvar_progresso(player, forcar=True)
    assert catalogo.progresso(BOOK).ouvidos_s == pytest.approx(130.0)


# --------------------------------------------------------------------------- #
#  Capitulo lido, livro concluido
# --------------------------------------------------------------------------- #
def _ultima_do_capitulo(player, cap: int) -> int:
    return max(i for i, e in enumerate(player.trilha) if e.capitulo == cap)


def test_passar_pela_ultima_frase_marca_o_capitulo_lido(runtime, catalogo, livro, monkeypatch):
    player = _abrir(runtime, livro)
    fim = _ultima_do_capitulo(player, 0)
    _fingir(player, monkeypatch, fim - 1, Estado.PLAYING)
    runtime._acompanhar_leitura(player)
    assert catalogo.capitulos_lidos(BOOK) == set()

    # A volta seguinte do vigia ja pegou a primeira frase do capitulo 2: a
    # ultima do capitulo 1 passou NO MEIO, e conta.
    _fingir(player, monkeypatch, fim + 1, Estado.PLAYING)
    runtime._acompanhar_leitura(player)
    assert catalogo.capitulos_lidos(BOOK) == {0}
    assert runtime.capitulos()["capitulos"][0]["lido"] is True
    assert runtime.capitulos()["capitulos"][1]["lido"] is False


def test_saltar_pelo_seletor_nao_le_o_capitulo(runtime, catalogo, livro, monkeypatch):
    player = _abrir(runtime, livro)
    _fingir(player, monkeypatch, 0, Estado.PLAYING)
    runtime._acompanhar_leitura(player)
    destino = _ultima_do_capitulo(player, 1) + 2
    assert destino - 0 > SALTO_NATURAL  # senao o teste nao discrimina nada
    _fingir(player, monkeypatch, destino, Estado.PLAYING)
    runtime._acompanhar_leitura(player)
    assert catalogo.capitulos_lidos(BOOK) == set()


def test_salto_seguido_de_play_nao_parece_leitura_continua(runtime, catalogo, livro, monkeypatch):
    # Entre o salto e o play o player passa por `carregando`: a corrente quebra.
    player = _abrir(runtime, livro)
    fim = _ultima_do_capitulo(player, 0)
    _fingir(player, monkeypatch, fim - 1, Estado.PLAYING)
    runtime._acompanhar_leitura(player)
    _fingir(player, monkeypatch, fim + 1, Estado.LOADING)
    runtime._acompanhar_leitura(player)
    _fingir(player, monkeypatch, fim + 2, Estado.PLAYING)
    runtime._acompanhar_leitura(player)
    assert catalogo.capitulos_lidos(BOOK) == set()


def test_pausar_no_meio_nao_quebra_a_corrente(runtime, catalogo, livro, monkeypatch):
    player = _abrir(runtime, livro)
    fim = _ultima_do_capitulo(player, 0)
    _fingir(player, monkeypatch, fim - 1, Estado.PLAYING)
    runtime._acompanhar_leitura(player)
    _fingir(player, monkeypatch, fim - 1, Estado.PAUSED)
    runtime._acompanhar_leitura(player)
    _fingir(player, monkeypatch, fim + 1, Estado.PLAYING)
    runtime._acompanhar_leitura(player)
    assert catalogo.capitulos_lidos(BOOK) == {0}


def test_ouvir_a_ultima_frase_do_livro_o_conclui(runtime, catalogo, livro, monkeypatch):
    player = _abrir(runtime, livro)
    ultima = len(player.trilha) - 1
    _fingir(player, monkeypatch, ultima - 1, Estado.PLAYING)
    runtime._acompanhar_leitura(player)
    assert BOOK not in catalogo.concluidos()
    _fingir(player, monkeypatch, ultima, Estado.STOPPED)
    runtime._acompanhar_leitura(player)
    assert BOOK in catalogo.concluidos()
    assert runtime.leitura()["concluido"] is True


def test_marcar_publica_evento_so_quando_muda(runtime, livro, monkeypatch):
    player = _abrir(runtime, livro)
    eventos = []
    monkeypatch.setattr(runtime.bus, "publicar", lambda tipo, **k: eventos.append(tipo))
    fim = _ultima_do_capitulo(player, 0)
    for _ in range(3):
        _fingir(player, monkeypatch, fim, Estado.PLAYING)
        runtime._acompanhar_leitura(player)
    assert eventos.count("leitura") == 1


# --------------------------------------------------------------------------- #
#  Recomecar do zero
# --------------------------------------------------------------------------- #
def test_recomecar_esquece_o_progresso_e_volta_pro_inicio(runtime, catalogo, livro, monkeypatch):
    player = _abrir(runtime, livro)
    alvo = _frase_do_capitulo(player, 2)
    catalogo.marcar_capitulo_lido(BOOK, 0)
    catalogo.marcar_capitulo_lido(BOOK, 1)
    catalogo.marcar_concluido(BOOK)
    id_marcador = catalogo.adicionar_marcador(BOOK, alvo.ord, "gostei daqui")
    runtime.fechar_livro()
    _salvar(catalogo, alvo, ouvidos=900.0)

    player = _abrir(runtime, livro)
    r = runtime.recomecar_do_zero()
    assert r["ok"] is True
    assert catalogo.progresso(BOOK) is None
    assert catalogo.capitulos_lidos(BOOK) == set()
    assert BOOK not in catalogo.concluidos()
    assert player.agora().pos.sentence_ord == player.trilha[0].ord
    # Marcador e anotacao dele, nao marca de progresso: fica.
    assert [m.id for m in catalogo.marcadores(BOOK)] == [id_marcador]

    # E nao regrava a posicao velha ao fechar.
    runtime.fechar_livro()
    assert catalogo.progresso(BOOK) is None


def test_recomecar_com_o_livro_no_fim_nao_o_remarca(runtime, catalogo, livro, monkeypatch):
    # Visto no app: o livro tinha acabado (estado `fim` na ultima frase), ele
    # apertou "Recomecar do zero", e a volta seguinte do vigia marcava o ultimo
    # capitulo e o "concluido" de novo.
    player = _abrir(runtime, livro)
    ultima = len(player.trilha) - 1
    _fingir(player, monkeypatch, ultima - 1, Estado.PLAYING)
    runtime._acompanhar_leitura(player)
    _fingir(player, monkeypatch, ultima, Estado.STOPPED)
    runtime._acompanhar_leitura(player)
    assert BOOK in catalogo.concluidos()

    runtime.recomecar_do_zero()
    for _ in range(3):  # o player continua em `fim` ate ele dar play
        runtime._acompanhar_leitura(player)
    assert BOOK not in catalogo.concluidos()
    assert catalogo.capitulos_lidos(BOOK) == set()


def test_recomecar_sem_livro_aberto_nao_derruba(runtime):
    assert runtime.recomecar_do_zero()["ok"] is False


# --------------------------------------------------------------------------- #
#  Biblioteca: etiquetas e pastas
# --------------------------------------------------------------------------- #
def _livro_no_catalogo(catalogo, book_id, caminho):
    catalogo.gravar(Livro(book_id=book_id, caminho=str(caminho), titulo=book_id, classe="prosa"))


def test_biblioteca_diz_quem_esta_lido_e_quem_esta_em_andamento(runtime, catalogo, tmp_path):
    for bid in ("lido", "andando", "novo"):
        _livro_no_catalogo(catalogo, bid, tmp_path / f"{bid}.pdf")
    catalogo.marcar_concluido("lido")
    catalogo.salvar_progresso(Progresso(book_id="lido"))
    catalogo.salvar_progresso(Progresso(book_id="andando"))
    livros = {b["book_id"]: b for b in runtime.biblioteca()["livros"]}
    assert (livros["lido"]["concluido"], livros["lido"]["em_andamento"]) == (True, False)
    assert (livros["andando"]["concluido"], livros["andando"]["em_andamento"]) == (False, True)
    assert (livros["novo"]["concluido"], livros["novo"]["em_andamento"]) == (False, False)


def test_biblioteca_manda_a_pasta_de_cada_livro(runtime, catalogo, tmp_path):
    raiz = tmp_path / "Livros"
    runtime.cfg.app.biblioteca.pastas = [str(raiz)]
    _livro_no_catalogo(catalogo, "a", raiz / "Classicos" / "a.pdf")
    _livro_no_catalogo(catalogo, "b", raiz / "Ficcao" / "Fantasia" / "b.pdf")
    _livro_no_catalogo(catalogo, "c", raiz / "c.pdf")
    livros = {b["book_id"]: b["pasta"] for b in runtime.biblioteca()["livros"]}
    assert livros == {"a": ["Classicos"], "b": ["Ficcao", "Fantasia"], "c": []}


def test_pasta_com_varias_raizes_leva_o_nome_da_raiz():
    raizes = [Path("D:/Livros"), Path("E:/Outros")]
    assert pasta_na_biblioteca(Path("E:/Outros/Ficcao/x.pdf"), raizes) == ["Outros", "Ficcao"]


def test_pasta_fora_das_raizes_cai_na_pasta_do_arquivo():
    assert pasta_na_biblioteca(Path("C:/solto/aqui/x.pdf"), [Path("D:/Livros")]) == ["aqui"]


# --------------------------------------------------------------------------- #
#  As rotas
# --------------------------------------------------------------------------- #
@pytest.fixture
def cliente(runtime):
    app = criar_app(runtime, token="t")
    with TestClient(app, base_url="http://127.0.0.1:8000", headers={"X-Aidio-Token": "t"}) as c:
        yield c


def test_rota_leitura_sem_livro(cliente):
    assert cliente.get("/api/leitura").json() == {"livro_aberto": False}


def test_rota_recomecar_e_post_e_so_vale_pro_livro_aberto(cliente, runtime, catalogo, livro):
    assert cliente.get("/api/recomecar").status_code == 405
    _abrir(runtime, livro)
    catalogo.marcar_capitulo_lido(BOOK, 0)
    r = cliente.post("/api/recomecar", json={})
    assert r.status_code == 200
    assert r.json()["capitulos_lidos"] == []


# --------------------------------------------------------------------------- #
#  Frases ouvidas — o grifo (1.3.0, pedido dele em 2026-10-25)
# --------------------------------------------------------------------------- #
def _tocar(runtime, player, monkeypatch, *indices, estado=Estado.PLAYING):
    """Uma volta do vigia por indice, todas no mesmo estado."""
    for i in indices:
        _fingir(player, monkeypatch, i, estado)
        runtime._acompanhar_leitura(player)


def test_catalogo_funde_intervalos_que_encostam_ou_cruzam(catalogo):
    catalogo.marcar_ouvidas(BOOK, 10, 12)
    catalogo.marcar_ouvidas(BOOK, 13, 15)  # encosta: 12 + 1
    catalogo.marcar_ouvidas(BOOK, 30, 31)
    catalogo.marcar_ouvidas(BOOK, 14, 20)  # cruza
    assert catalogo.ouvidas(BOOK) == [(10, 20), (30, 31)]
    catalogo.marcar_ouvidas(BOOK, 5, 40)  # engole os dois
    assert catalogo.ouvidas(BOOK) == [(5, 40)]
    assert catalogo.ouvidas("outro-livro") == []


def test_frase_so_vira_ouvida_quando_a_seguinte_comeca(runtime, catalogo, livro, monkeypatch):
    player = _abrir(runtime, livro)
    ords = [e.ord for e in player.trilha]
    _tocar(runtime, player, monkeypatch, 0)
    assert catalogo.ouvidas(BOOK) == []  # a frase 0 ainda esta tocando
    _tocar(runtime, player, monkeypatch, 1, 2)
    assert catalogo.ouvidas(BOOK) == [(ords[0], ords[1])]
    assert runtime.leitura()["ouvidas"] == [[ords[0], ords[1]]]


def test_salto_nao_grifa_o_que_foi_pulado(runtime, catalogo, livro, monkeypatch):
    player = _abrir(runtime, livro)
    ords = [e.ord for e in player.trilha]
    destino = SALTO_NATURAL + 3
    _tocar(runtime, player, monkeypatch, 0, 1, destino, destino + 1)
    # Ouviu 0 e (destino); o meio foi pulado e e exatamente o que o grifo mostra.
    assert catalogo.ouvidas(BOOK) == [(ords[0], ords[0]), (ords[destino], ords[destino])]


def test_pausar_nao_grifa_a_frase_interrompida(runtime, catalogo, livro, monkeypatch):
    player = _abrir(runtime, livro)
    _tocar(runtime, player, monkeypatch, 0)
    _tocar(runtime, player, monkeypatch, 0, estado=Estado.PAUSED)
    assert catalogo.ouvidas(BOOK) == []


def test_o_fim_do_livro_grifa_a_ultima_frase_uma_vez(runtime, catalogo, livro, monkeypatch):
    player = _abrir(runtime, livro)
    ultima = len(player.trilha) - 1
    eventos = []
    monkeypatch.setattr(runtime.bus, "publicar", lambda tipo, **k: eventos.append((tipo, k)))
    _tocar(runtime, player, monkeypatch, ultima - 1)
    # O player fica parado no `fim`; o vigia ve isso 4 vezes por segundo.
    _tocar(runtime, player, monkeypatch, ultima, ultima, ultima, estado=Estado.STOPPED)
    fim = player.trilha[ultima].ord
    assert catalogo.ouvidas(BOOK) == [(player.trilha[ultima - 1].ord, fim)]
    assert [k for t, k in eventos if t == "ouvidas"] == [
        {"book_id": BOOK, "de": player.trilha[ultima - 1].ord, "ate": fim}
    ]


def test_recomecar_apaga_os_grifos(runtime, catalogo, livro, monkeypatch):
    player = _abrir(runtime, livro)
    _tocar(runtime, player, monkeypatch, 0, 1, 2)
    assert catalogo.ouvidas(BOOK)
    runtime.recomecar_do_zero()
    assert catalogo.ouvidas(BOOK) == []
    assert runtime.leitura()["ouvidas"] == []


# --------------------------------------------------------------------------- #
#  Marcar capitulo / livro como lido na mao (1.3.0)
# --------------------------------------------------------------------------- #
def test_marcar_capitulo_como_lido(runtime, catalogo, livro):
    _abrir(runtime, livro)
    r = runtime.marcar_lido({"capitulo": 1, "lido": True})
    assert r["ok"] is True
    assert r["capitulos_lidos"] == [1]
    assert r["concluido"] is False
    # Marcar na mao NAO grifa: grifo e o que foi ouvido.
    assert r["ouvidas"] == []


def test_todos_os_capitulos_lidos_concluem_o_livro(runtime, catalogo, livro):
    # O caso dele: ouviu tudo menos o prefacio, e marcou o prefacio na mao.
    _abrir(runtime, livro)
    catalogo.marcar_capitulo_lido(BOOK, 1)
    catalogo.marcar_capitulo_lido(BOOK, 2)
    assert runtime.marcar_lido({"capitulo": 0})["concluido"] is True


def test_ouvir_o_ultimo_capitulo_que_faltava_conclui_o_livro(runtime, catalogo, livro, monkeypatch):
    # O mesmo pela leitura: os outros ja lidos, e o que faltava NAO e o ultimo.
    player = _abrir(runtime, livro)
    catalogo.marcar_capitulo_lido(BOOK, 1)
    catalogo.marcar_capitulo_lido(BOOK, 2)
    fim = _ultima_do_capitulo(player, 0)
    _tocar(runtime, player, monkeypatch, fim - 1, fim + 1)
    assert BOOK in catalogo.concluidos()


def test_desmarcar_capitulo_tira_o_livro_de_lido(runtime, catalogo, livro):
    _abrir(runtime, livro)
    runtime.marcar_lido({"livro": True})
    r = runtime.marcar_lido({"capitulo": 2, "lido": False})
    assert r["capitulos_lidos"] == [0, 1]
    assert r["concluido"] is False


def test_marcar_livro_marca_todos_os_capitulos(runtime, catalogo, livro):
    _abrir(runtime, livro)
    r = runtime.marcar_lido({"livro": True})
    assert r["capitulos_lidos"] == [0, 1, 2]
    assert r["concluido"] is True
    r = runtime.marcar_lido({"livro": False})
    assert (r["capitulos_lidos"], r["concluido"]) == ([], False)


def test_desfazer_volta_exatamente_ao_que_era(runtime, catalogo, livro):
    # Desfazer "marcar o livro" nao pode apagar o capitulo que ele OUVIU antes.
    _abrir(runtime, livro)
    catalogo.marcar_capitulo_lido(BOOK, 0)
    foto = {"capitulos_lidos": runtime.leitura()["capitulos_lidos"], "concluido": False}
    runtime.marcar_lido({"livro": True})
    r = runtime.marcar_lido({"restaurar": foto})
    assert (r["capitulos_lidos"], r["concluido"]) == ([0], False)


def test_marcar_capitulo_sem_nada_para_ouvir_e_recusado(runtime, livro):
    _abrir(runtime, livro)
    assert runtime.marcar_lido({"capitulo": 99})["ok"] is False
    assert runtime.marcar_lido({})["ok"] is False


def test_marcar_lido_sem_livro_aberto_nao_derruba(runtime):
    assert runtime.marcar_lido({"livro": True})["ok"] is False


def test_marcar_lido_publica_o_estado_novo(runtime, livro, monkeypatch):
    _abrir(runtime, livro)
    eventos = []
    monkeypatch.setattr(runtime.bus, "publicar", lambda tipo, **k: eventos.append((tipo, k)))
    runtime.marcar_lido({"capitulo": 0})
    leitura = [k for t, k in eventos if t == "leitura"]
    assert leitura and leitura[-1]["capitulos_lidos"] == [0]


def test_rota_lido_e_post(cliente, runtime, livro):
    assert cliente.get("/api/lido").status_code == 405
    _abrir(runtime, livro)
    r = cliente.post("/api/lido", json={"capitulo": 0, "lido": True})
    assert r.status_code == 200
    assert r.json()["capitulos_lidos"] == [0]
