"""A fila do "deixe este livro pronto" (M7), headless.

Nenhum teste aqui carrega modelo de voz: o `Sintetizador` e trocado por um
falso que devolve um bloco constante por frase. O que se mede e o
comportamento da FILA — quem trabalha, quando para, o que acontece ao cancelar
e o que sobra no disco —, nao a qualidade do audio, que e assunto do M1.

O criterio do M7 e "preparar um livro em background e confirmar playback
instantaneo com CPU ~0". A parte verificavel sem ouvido e esta: depois de
preparar, **nao sobra frase nenhuma pra sintetizar**.
"""

from __future__ import annotations

import time

import numpy as np
import pytest

from aidiobook.ingest.base import Block, Chapter, Document, Sentence
from aidiobook.player.preparo import Pedido, Preparador
from aidiobook.settings import Config
from aidiobook.tts.base import Fala

TAXA = 24000
# 64 hexadecimais: `export.guardar` recusa qualquer outra coisa, e com razao —
# este valor vira nome de pasta.
BOOK_ID = "a" * 64


class SintFalso:
    """O texto da frase E o `ord` dela. Registra o que foi pedido."""

    sample_rate = TAXA

    def __init__(self, *_a, **_k) -> None:
        self.velocidade = 1.0

    def escolher(self, _idioma):  # noqa: ANN001, ANN202
        return type("E", (), {"velocidade": 1.0})()

    def perfil(self, _idiomas):  # noqa: ANN001, ANN202
        return type(
            "P",
            (),
            {"sample_rate": TAXA, "chave": lambda _s: "teste", "como_dict": lambda _s: {}},
        )()

    def falar(self, texto: str, *, idioma: str = "") -> Fala:  # noqa: ARG002
        o = int(texto)
        CHAMADAS.append(o)
        if DEMORA:
            time.sleep(DEMORA[0])
        return Fala(np.full(int(TAXA * 0.02), 0.1 + 0.01 * o, dtype=np.float32), TAXA)

    def fechar(self) -> None:
        pass


CHAMADAS: list[int] = []
DEMORA: list[float] = []


def livro(capitulos: int = 2, por_capitulo: int = 3) -> Document:
    proximo = 0
    caps = []
    for c in range(capitulos):
        frases = []
        for _ in range(por_capitulo):
            frases.append(
                Sentence(ord=proximo, text=str(proximo), speech=str(proximo), lang="pt",
                         char_start=0)
            )
            proximo += 1
        caps.append(
            Chapter(idx=c, title=f"Cap {c + 1}",
                    blocks=[Block(idx=0, kind="para", text="", sentences=frases)])
        )
    return Document(book_id=BOOK_ID, title="Livro de Teste", chapters=caps)


@pytest.fixture(autouse=True)
def tts_falso(monkeypatch):
    """Troca o `Sintetizador` de verdade e zera os contadores do modulo."""
    from aidiobook.tts import registry as tts_reg

    CHAMADAS.clear()
    DEMORA.clear()
    monkeypatch.setattr(tts_reg, "Sintetizador", SintFalso)


@pytest.fixture
def doc_falso(monkeypatch):
    """`ingest.abrir` devolve sempre o mesmo documento, sem tocar em disco."""
    doc = livro()

    from aidiobook.ingest import registry as ingest

    monkeypatch.setattr(ingest, "abrir", lambda *_a, **_k: doc)
    return doc


def config(*, cpu: int = 100, ativo: bool = True, a_frente: int = 2) -> Config:
    cfg = Config()
    cfg.app.leitor.pausa_entre_frases_ms = 0
    cfg.app.leitor.pausa_entre_paragrafos_ms = 0
    cfg.desempenho.prerender.ativo = ativo
    cfg.desempenho.prerender.capitulos_a_frente = a_frente
    cfg.desempenho.prerender.pausar_se_cpu_acima_de = cpu
    return cfg


def pedido(**k) -> Pedido:
    return Pedido(book_id=BOOK_ID, caminho="/nao/importa.pdf", titulo="Livro de Teste", **k)


def esperar(condicao, timeout=10.0, passo=0.02) -> bool:
    limite = time.monotonic() + timeout
    while time.monotonic() < limite:
        if condicao():
            return True
        time.sleep(passo)
    return False


# --------------------------------------------------------------------------- #
#  O basico
# --------------------------------------------------------------------------- #
def test_prepara_o_LIVRO_INTEIRO_e_nao_so_a_janela_do_pre_render(doc_falso):
    """O que distingue preparar de pre-renderizar.

    `capitulos_a_frente` existe pra limitar o que o app faz por conta propria —
    com ele em 0 e `ativo: False` o pre-render nem sobe. Preparar foi PEDIDO,
    com nome e botao: tem que sintetizar o livro do comeco ao fim mesmo assim.
    """
    p = Preparador(config(ativo=False, a_frente=0), pode_trabalhar=lambda: True)
    try:
        p.enfileirar(pedido())
        assert esperar(lambda: p.andamento()["estado"] == "pronto")
    finally:
        p.fechar()

    assert sorted(CHAMADAS) == [e.ord for c in doc_falso.chapters for b in c.blocks
                                for e in b.sentences]
    assert p.andamento()["feitas"] == p.andamento()["total"] == 6


def test_livro_JA_preparado_nao_sintetiza_nada_de_novo(doc_falso):
    """E o ponto inteiro do M7: na segunda vez, CPU ~0.

    Aqui isso e uma assercao e nao uma impressao — zero chamadas ao TTS.
    """
    cfg = config()
    primeiro = Preparador(cfg, pode_trabalhar=lambda: True)
    primeiro.enfileirar(pedido())
    assert esperar(lambda: primeiro.andamento()["estado"] == "pronto")
    primeiro.fechar()
    assert CHAMADAS, "o primeiro preparo tinha que ter sintetizado alguma coisa"

    CHAMADAS.clear()
    segundo = Preparador(cfg, pode_trabalhar=lambda: True)
    try:
        segundo.enfileirar(pedido())
        assert esperar(lambda: segundo.andamento()["estado"] == "pronto")
    finally:
        segundo.fechar()
    assert CHAMADAS == []


# --------------------------------------------------------------------------- #
#  Nunca junto com a leitura
# --------------------------------------------------------------------------- #
def test_com_livro_ABERTO_o_preparo_espera(doc_falso):
    """Dois `Renderizador` vivos sao duas sessoes ONNX — o dobro dos nucleos
    que `inferencia.threads` promete. A restricao no. 2 proibe isso, entao o
    preparo cede a vez pra leitura e diz na tela que esta cedendo."""
    aberto = [True]
    p = Preparador(config(), pode_trabalhar=lambda: not aberto[0])
    try:
        p.enfileirar(pedido())
        assert esperar(lambda: "esperando" in p.andamento()["estado"])
        assert CHAMADAS == [], "nao pode sintetizar com livro aberto"

        aberto[0] = False  # ele fechou o livro
        assert esperar(lambda: p.andamento()["estado"] == "pronto")
    finally:
        p.fechar()
    assert CHAMADAS, "fechou o livro e o preparo tinha que ter recomecado"


def test_estimativa_de_tempo_aparece_e_nao_chuta_na_primeira_frase(monkeypatch):
    """Ele disse "só demora dms" sem ter como saber quanto era "dms".

    A estimativa vem do ritmo OBSERVADO, e nao de um RTF de tabela: medido no
    acervo dele, o mesmo sintetizador da RTF ~0,5 numa frase sintetica e ~0,76
    nas frases de verdade. E nao pode sair na primeira frase, que carrega o
    modelo — extrapolar isso erraria por horas num livro grande.
    """
    from aidiobook.ingest import registry as ingest

    grande = livro(capitulos=4, por_capitulo=6)  # 24 frases
    monkeypatch.setattr(ingest, "abrir", lambda *_a, **_k: grande)
    # 0,3 s por frase: o aviso sai de 2 em 2 s (`INTERVALO_AVISO_S`), entao um
    # livro que termina em 1 s acabaria ANTES do primeiro numero — e o teste
    # mediria o relogio do aviso, nao a estimativa.
    DEMORA.append(0.3)

    p = Preparador(config(), pode_trabalhar=lambda: True)
    try:
        p.enfileirar(pedido())
        assert esperar(lambda: p.andamento()["restante_s"] is not None, timeout=20.0)
        a = p.andamento()
        assert a["restante_s"] > 0
        # 24 frases a 0,3 s dao ~7 s no total; o que falta tem que caber nisso
        # com folga generosa, senao a conta esta extrapolando outra coisa.
        assert a["restante_s"] < 30
    finally:
        p.fechar()


def test_estimativa_NAO_sai_com_uma_frase_so():
    """A primeira frase carrega o modelo (~1,5 s medidos): extrapolar isso num
    livro de 9.000 frases erraria por horas justamente no instante em que ele
    esta olhando a tela.

    Testado na funcao e nao pela fila de proposito — o aviso sai de 2 em 2 s, e
    por essa janela nunca da pra OBSERVAR o estado de "uma frase feita".
    """

    class RenderFalso:
        def __init__(self, n: int) -> None:
            self.sintetizadas = n

    agora = time.monotonic()
    assert Preparador._restante(RenderFalso(1), agora - 1.0, 1, 9000) is None
    assert Preparador._restante(RenderFalso(4), agora - 4.0, 4, 9000) is None
    estimado = Preparador._restante(RenderFalso(5), agora - 5.0, 5, 9005)
    assert estimado is not None
    # 1 s por frase observado, 9.000 frases restantes -> ~9.000 s.
    assert 8000 < estimado < 10000


def test_preparo_em_ESPERA_ainda_da_pra_cancelar(doc_falso):
    """Senao vira um item preso: ele abre um livro, o preparo fica esperando,
    e a tela nao oferece "Parar" porque nada esta "trabalhando"."""
    p = Preparador(config(), pode_trabalhar=lambda: False)
    try:
        p.enfileirar(pedido())
        assert esperar(lambda: "esperando" in p.andamento()["estado"])
        a = p.andamento()
        assert a["book_id"] and a["trabalhando"] is True

        p.cancelar(BOOK_ID)
        assert esperar(lambda: p.andamento()["estado"] == "parado")
        assert p.andamento()["na_fila"] == []
    finally:
        p.fechar()


def test_esperar_nao_zera_a_barra_do_que_ja_foi_narrado(doc_falso):
    """Ele abre um livro no meio do preparo: o progresso tem que continuar na
    tela. Zerar faria parecer que a espera jogou o trabalho fora."""
    DEMORA.append(0.1)
    aberto = [False]
    p = Preparador(config(), pode_trabalhar=lambda: not aberto[0])
    try:
        p.enfileirar(pedido())
        assert esperar(lambda: p.andamento()["feitas"] >= 1)
        aberto[0] = True
        assert esperar(lambda: "esperando" in p.andamento()["estado"])
        # Varias voltas do supervisor, pra pegar o retrato DELE e nao o do
        # `_acompanhar`, que e quem tinha o numero na mao.
        time.sleep(2.5)
        a = p.andamento()
        assert a["feitas"] >= 1 and a["total"] == 6
    finally:
        p.fechar()


def test_abrir_um_livro_NO_MEIO_interrompe_o_preparo(doc_falso):
    """E o caso que importa: ele manda preparar e resolve ler AGORA."""
    DEMORA.append(0.15)  # cada frase demora, pra dar tempo de interromper
    aberto = [False]
    p = Preparador(config(), pode_trabalhar=lambda: not aberto[0])
    try:
        p.enfileirar(pedido())
        assert esperar(lambda: len(CHAMADAS) >= 1)
        aberto[0] = True
        assert esperar(lambda: "esperando" in p.andamento()["estado"])
        feitas = len(CHAMADAS)
        time.sleep(0.4)
        assert len(CHAMADAS) == feitas, "continuou sintetizando com o livro aberto"
    finally:
        p.fechar()


# --------------------------------------------------------------------------- #
#  Fila e cancelamento
# --------------------------------------------------------------------------- #
def test_cancelar_nao_joga_fora_o_que_ja_foi_sintetizado(doc_falso):
    """Interromper custa os segundos de recarregar o modelo, nunca o trabalho:
    o cache e por frase e o preparo seguinte continua de onde parou."""
    DEMORA.append(0.15)
    p = Preparador(config(), pode_trabalhar=lambda: True)
    try:
        p.enfileirar(pedido())
        assert esperar(lambda: len(CHAMADAS) >= 2)
        p.cancelar(BOOK_ID)
        assert esperar(lambda: p.andamento()["estado"] == "parado")
        ja_feitas = set(CHAMADAS)

        DEMORA.clear()
        CHAMADAS.clear()
        p.enfileirar(pedido())
        assert esperar(lambda: p.andamento()["estado"] == "pronto")
    finally:
        p.fechar()
    assert not (set(CHAMADAS) & ja_feitas), "re-sintetizou frase que ja estava no cache"


def test_o_livro_EM_CURSO_nao_aparece_como_proximo_da_fila(doc_falso):
    """Ele continua na fila (e o que faz pausar e retomar do mesmo ponto), mas
    a tela nao pode dizer "na fila depois deste: <o que esta rodando>" — foi
    exatamente o que apareceu no primeiro teste na janela."""
    DEMORA.append(0.2)
    p = Preparador(config(), pode_trabalhar=lambda: True)
    try:
        p.enfileirar(pedido())
        assert esperar(lambda: p.andamento()["trabalhando"])
        a = p.andamento()
        assert a["titulo"] == "Livro de Teste"
        assert a["na_fila"] == []
    finally:
        p.fechar()


def test_o_mesmo_livro_duas_vezes_nao_entra_duas_vezes_na_fila(doc_falso):
    """Clicar "Preparar" duas vezes no mesmo livro nao o narra duas vezes.

    O segundo livro esta aqui pra que a fila seja OBSERVAVEL: o primeiro e o
    que esta em curso, e o retrato esconde esse de proposito.
    """
    outro = Pedido(book_id="d" * 64, caminho="/outro.pdf", titulo="Outro Livro")
    p = Preparador(config(), pode_trabalhar=lambda: False)
    try:
        p.enfileirar(pedido())
        segundo = p.enfileirar(pedido())
        p.enfileirar(outro)
        assert segundo["ja_estava"] is True
        assert esperar(lambda: p.andamento()["na_fila"] == ["Outro Livro"])
    finally:
        p.fechar()


# --------------------------------------------------------------------------- #
#  Exportar o livro inteiro
# --------------------------------------------------------------------------- #
def test_guardar_exporta_TODOS_os_capitulos(doc_falso):
    """"Exportar livro inteiro" so pode existir depois do preparo: antes,
    metade dos capitulos nao teria MP3 e a exportacao sairia pela metade sem
    nada avisando."""
    from aidiobook.player import export

    p = Preparador(config(), pode_trabalhar=lambda: True)
    try:
        p.enfileirar(pedido(guardar=True))
        assert esperar(lambda: p.andamento()["estado"] == "pronto")
    finally:
        p.fechar()

    guardados = export.listar()
    assert len(guardados) == 1
    assert sorted(guardados[0].capitulos) == [0, 1]


def test_sem_guardar_nada_vai_pra_pasta_de_export(doc_falso):
    """O contrapeso: preparar e encher o cache, nao exportar. Sem isto,
    preparar um livro de 10 h duplicaria 700 MB que ninguem pediu."""
    from aidiobook.player import export

    p = Preparador(config(), pode_trabalhar=lambda: True)
    try:
        p.enfileirar(pedido())
        assert esperar(lambda: p.andamento()["estado"] == "pronto")
    finally:
        p.fechar()

    assert export.listar() == []


# --------------------------------------------------------------------------- #
#  Nada disso pode derrubar o app
# --------------------------------------------------------------------------- #
def test_livro_sem_texto_vira_erro_na_tela_e_sai_da_fila(monkeypatch):
    from aidiobook.ingest import registry as ingest

    monkeypatch.setattr(ingest, "abrir", lambda *_a, **_k: None)
    p = Preparador(config(), pode_trabalhar=lambda: True)
    try:
        p.enfileirar(pedido())
        assert esperar(lambda: p.andamento()["erro"] != "")
        assert p.andamento()["na_fila"] == []
    finally:
        p.fechar()


def test_erro_no_meio_nao_mata_o_supervisor(monkeypatch, doc_falso):
    """Um livro ruim nao pode levar a fila junto — o proximo tem que rodar."""
    from aidiobook.ingest import registry as ingest

    explodiu = [False]

    def abrir(*_a, **_k):
        if not explodiu[0]:
            explodiu[0] = True
            raise RuntimeError("PDF podre (teste)")
        return doc_falso

    monkeypatch.setattr(ingest, "abrir", abrir)
    p = Preparador(config(), pode_trabalhar=lambda: True)
    try:
        p.enfileirar(pedido())
        assert esperar(lambda: p.andamento()["erro"] != "")
        p.enfileirar(pedido())
        assert esperar(lambda: p.andamento()["estado"] == "pronto")
    finally:
        p.fechar()


def test_preparador_parado_nao_sobe_thread_nenhuma():
    """Um app aberto sem nada pra preparar nao paga worker."""
    p = Preparador(config(), pode_trabalhar=lambda: True)
    assert p._worker is None
    assert p.andamento()["trabalhando"] is False
    p.fechar()


def test_o_andamento_e_um_RETRATO_e_nao_o_objeto_vivo(doc_falso):
    """A UI serializa isto num WebSocket. Se fosse o objeto vivo, o numero
    mudaria no meio da serializacao."""
    p = Preparador(config(), pode_trabalhar=lambda: False)
    try:
        p.enfileirar(pedido())
        a = p.andamento()
        b = p.andamento()
        assert a == b and a is not b
    finally:
        p.fechar()


def test_preparo_publica_andamento_pra_quem_quiser_ouvir(doc_falso):
    """A tela nao pode ficar perguntando de 200 em 200 ms — o `Runtime` liga
    isto no EventBus e o numero anda sozinho."""
    vistos: list[str] = []
    p = Preparador(
        config(), pode_trabalhar=lambda: True, avisar=lambda a: vistos.append(a.estado)
    )
    try:
        p.enfileirar(pedido())
        assert esperar(lambda: "pronto" in vistos)
    finally:
        p.fechar()
