"""O player e o pre-render, headless.

Nenhum teste aqui abre alto-falante: o `DispositivoNulo` em modo manual poe o
teste no lugar do callback do PortAudio, e e o teste que decide quando puxar
audio. Isso permite verificar exatamente as coisas que so aparecem no ouvido —
frase fora de ordem, audio velho vazando depois de um seek, buraco no meio.

Cada frase falsa e um bloco de valor CONSTANTE que codifica o `ord` dela
(`0,1 + 0,01 * ord`), entao o audio drenado se decodifica de volta numa lista de
`ord`. E o que torna "tocou na ordem certa, sem buraco" uma assercao e nao uma
impressao.
"""

from __future__ import annotations

import logging
import threading
import time

import numpy as np
import pytest

from aidiobook.ingest.base import Block, Chapter, Document, Sentence
from aidiobook.player import engine, position
from aidiobook.player.audiocache import CacheDeAudio
from aidiobook.player.prerender import Renderizador
from aidiobook.settings import Config, Prerender
from aidiobook.tts.base import Fala, TTSIndisponivel

TAXA = 24000
DURACAO = 0.05  # s por frase: 1.200 amostras


# --------------------------------------------------------------------------- #
#  Instrumentos
# --------------------------------------------------------------------------- #
def _valor(ord_: int) -> float:
    # Longe do limiar de -50 dBFS do `aparar_silencio`, senao a frase inteira
    # seria aparada e o teste mediria o instrumento, nao o player.
    return 0.1 + 0.01 * ord_


def ords(saida: np.ndarray) -> list[int]:
    """Audio drenado -> a sequencia de frases que se ouviu (sem repeticao)."""
    fora: list[int] = []
    anterior = None
    for v in saida:
        if abs(float(v)) < 1e-3:
            continue  # pausa/silencio
        o = round((float(v) - 0.1) / 0.01)
        if o != anterior:
            fora.append(o)
            anterior = o
    return fora


class SintFalso:
    """Um `Sintetizador` de mentira. O texto da frase E o `ord` dela."""

    def __init__(self, *, falhar_em=(), indisponivel_em=(), segurar_em=None, atraso=0.0) -> None:
        self.sample_rate = TAXA
        self.velocidade = 1.0
        self.chamadas: list[int] = []
        self.fechado = False
        self._falhar = set(falhar_em)
        self._indisponivel = set(indisponivel_em)
        self.segurar_em = segurar_em
        self.liberar = threading.Event()
        self.chegou = threading.Event()
        self._atraso = atraso

    def falar(self, texto: str, *, idioma: str = "") -> Fala:
        o = int(texto)
        self.chamadas.append(o)
        if o in self._indisponivel:
            raise TTSIndisponivel("modelo de voz nao encontrado (teste)")
        if o in self._falhar:
            raise ValueError("frase ruim (teste)")
        if o == self.segurar_em:
            self.chegou.set()
            self.liberar.wait(5.0)
        if self._atraso:
            time.sleep(self._atraso)
        n = int(TAXA * DURACAO)
        return Fala(np.full(n, _valor(o), dtype=np.float32), TAXA)

    def fechar(self) -> None:
        self.fechado = True


def livro(*capitulos: list[tuple[str, int]]) -> Document:
    """`livro([("para", 3)], [("para", 2)])` -> 2 capitulos, ords 0..4."""
    proximo = 0
    caps = []
    for c, blocos in enumerate(capitulos):
        montados = []
        for b, (kind, quantas) in enumerate(blocos):
            frases = []
            for _ in range(quantas):
                frases.append(
                    Sentence(
                        ord=proximo,
                        text=str(proximo),
                        speech=str(proximo),
                        lang="pt",
                        char_start=0,
                    )
                )
                proximo += 1
            montados.append(Block(idx=b, kind=kind, text="", sentences=frases))
        caps.append(Chapter(idx=c, title=f"Cap {c + 1}", blocks=montados))
    return Document(book_id="livro-de-teste", title="Teste", chapters=caps)


def config(*, ring_s=30, prerender=True, a_frente=2, cpu=100, pausas=0) -> Config:
    cfg = Config()
    cfg.app.leitor.pausa_entre_frases_ms = pausas
    cfg.app.leitor.pausa_entre_paragrafos_ms = pausas
    cfg.desempenho.audio.ring_segundos = ring_s
    cfg.desempenho.prerender.ativo = prerender
    cfg.desempenho.prerender.capitulos_a_frente = a_frente
    cfg.desempenho.prerender.pausar_se_cpu_acima_de = cpu
    return cfg


def montar_player(tmp_path, doc, *, sint=None, cfg=None):
    cfg = cfg or config()
    sint = sint or SintFalso()
    trilha = position.montar(doc, cfg.app.leitor)

    def fabrica():
        cache = CacheDeAudio(
            doc.book_id,
            chave_perfil=f"teste-{sint.velocidade:.2f}x",
            sample_rate=TAXA,
            parser_versao=doc.parser_version,
            raiz=tmp_path,
        )
        cache.preparar()
        return cache

    render = Renderizador(sint, fabrica(), trilha, cfg.desempenho.prerender)
    disp = engine.DispositivoNulo(automatico=False)
    p = engine.Player(doc, cfg, trilha, render, fabrica, dispositivo=disp, velocidade=1.0)
    return p, disp, sint


def esperar(condicao, timeout=5.0, passo=0.01):
    limite = time.monotonic() + timeout
    while time.monotonic() < limite:
        if condicao():
            return True
        time.sleep(passo)
    return False


def drenar_tudo(disp, blocos=60, n=4096):
    return np.concatenate([disp.bombear(n) for _ in range(blocos)])


@pytest.fixture
def doc():
    return livro([("para", 3), ("para", 2)], [("para", 3)])


# --------------------------------------------------------------------------- #
#  O basico: ordem e ausencia de buraco
# --------------------------------------------------------------------------- #
def test_toca_as_frases_na_ordem_e_sem_buraco(tmp_path, doc):
    p, disp, _sint = montar_player(tmp_path, doc)
    with p:
        p.tocar()
        assert esperar(lambda: p.prerender.sintetizadas >= len(p.trilha))
        saida = drenar_tudo(disp)
        assert ords(saida) == [e.ord for e in p.trilha]
        assert p.agora().underruns == 0


def test_a_pausa_de_paragrafo_entra_no_audio(tmp_path):
    doc = livro([("para", 1), ("para", 1)])
    p, disp, _ = montar_player(tmp_path, doc, cfg=config(pausas=400))
    with p:
        p.tocar()
        assert esperar(lambda: p.prerender.sintetizadas >= 2)
        saida = drenar_tudo(disp, blocos=20)
        # 2 frases de 0,05 s + 2 pausas de 0,4 s = 0,9 s de conteudo.
        soados = int(np.flatnonzero(np.abs(saida) > 1e-3)[-1]) + 1
        assert soados == pytest.approx(int(TAXA * 0.9) - int(TAXA * 0.4), abs=TAXA * 0.02)


def test_o_fim_do_livro_para_o_player(tmp_path, doc):
    p, disp, _ = montar_player(tmp_path, doc)
    with p:
        p.tocar()
        assert esperar(lambda: p.prerender.sintetizadas >= len(p.trilha))
        drenar_tudo(disp)
        assert esperar(lambda: p.estado is engine.Estado.STOPPED)


def test_o_dispositivo_so_abre_com_o_ring_ja_cheio(tmp_path):
    """Regressao medida em audio real: sem prebuffer, o stream comeca a puxar no
    mesmo instante em que a 1a frase entra no engine e a leitura abre com uma
    dezena de underruns. Nao e buraco no meio da narracao — mas suja justamente
    o numero que existe pra detectar buraco no meio da narracao."""
    doc = livro([("para", 40)])  # audio de sobra pra encher 1,5 s de prebuffer
    p, disp, _ = montar_player(tmp_path, doc)
    with p:
        p.tocar()
        # Drena JA, sem esperar nada: e o que a placa de som faz.
        drenar_tudo(disp, blocos=10, n=1024)
        assert p.agora().underruns == 0


def test_dispositivo_nulo_cumpre_o_protocolo():
    assert isinstance(engine.DispositivoNulo(), engine.Dispositivo)


# --------------------------------------------------------------------------- #
#  Pause: o stream fica aberto e o ring fica intacto
# --------------------------------------------------------------------------- #
def test_pausado_devolve_zeros_sem_drenar_e_sem_fechar_o_dispositivo(tmp_path, doc):
    p, disp, _ = montar_player(tmp_path, doc)
    with p:
        p.tocar()
        assert esperar(lambda: p.agora().ring_segundos > 0)
        disp.bombear(512)
        p.pausar()

        antes = p.agora().ring_segundos
        saida = disp.bombear(4096)
        assert np.allclose(saida, 0.0), "pausado tem que sair silencio"
        assert p.agora().ring_segundos == pytest.approx(antes)
        assert disp.aberto, "pause NAO fecha o stream — retomar tem que ser instantaneo"
        assert p.agora().underruns == 0, "nao drenar nao e underrun"


def test_pausar_no_instante_seguinte_ao_play_funciona(tmp_path, doc):
    """Regressao: `pausar()` so aceitava PLAYING, e entre o `tocar()` e a
    primeira amostra o estado e LOADING por ate uma volta do vigia. O botao
    "nao fazia nada" exatamente quando ele mais e apertado."""
    p, disp, _ = montar_player(tmp_path, doc)
    with p:
        p.tocar()
        p.pausar()
        assert p.estado is engine.Estado.PAUSED
        assert np.allclose(disp.bombear(4096), 0.0)


def test_o_botao_tocar_COMECA_quando_o_livro_so_foi_aberto(tmp_path, doc):
    """Regressao do unico caminho que o usuario tem pra dar play.

    `abrir_arquivo()` monta o player e nao toca, entao a janela sempre encontra
    o player em IDLE. O botao manda `alternar`, e `alternar` caia em `pausar()`,
    que ignora quem nao esta tocando: clique sem efeito, sem erro, pra sempre.

    Todo o resto da suite chama `p.tocar()` na primeira linha — e e por isso que
    478 testes passavam com o app mudo. Este chama o que a UI chama.
    """
    p, disp, _ = montar_player(tmp_path, doc)
    with p:
        assert p.estado is engine.Estado.IDLE, "abrir um livro nao toca (de proposito)"
        p.alternar_pausa()
        assert esperar(lambda: p.prerender.sintetizadas >= 2)
        assert ords(drenar_tudo(disp, blocos=10))[:2] == [0, 1]


def test_tocar_depois_do_fim_do_livro_recomeca(tmp_path):
    """STOPPED tambem e "nunca vai tocar sozinho de novo".

    O livro acaba, o ring e o dispositivo fecham, e o botao volta a dizer
    "Tocar". Se `alternar` so soubesse pausar e retomar, ele viraria enfeite no
    fim de cada livro — e o fim de livro e comum: ele ouve de fundo o dia todo.
    """
    p, disp, _ = montar_player(tmp_path, livro([("para", 2)]))
    with p:
        p.tocar()
        assert esperar(lambda: p.prerender.sintetizadas >= 2)
        drenar_tudo(disp, blocos=10)
        p.parar()
        assert p.estado is engine.Estado.STOPPED

        p.alternar_pausa()
        assert esperar(lambda: p.estado in (engine.Estado.LOADING, engine.Estado.PLAYING))


def test_mover_depois_do_fim_do_livro_move_o_que_a_tela_mostra(tmp_path):
    """No fim, o ring ainda lembra a ultima frase que soou — e o `agora()` le dele.

    Visto no app: "Recomecar do zero" num livro que tinha acabado deixava a
    tela na ultima frase, porque o salto parado so movia o cursor.
    """
    p, disp, _ = montar_player(tmp_path, livro([("para", 3)], [("para", 3)]))
    with p:
        p.tocar()
        assert esperar(lambda: p.prerender.sintetizadas >= len(p.trilha))
        drenar_tudo(disp, blocos=40)
        assert esperar(lambda: p.estado is engine.Estado.STOPPED)
        assert p.agora().indice == len(p.trilha) - 1

        p.ir_para_ord(p.trilha[0].ord)
        assert p.estado is engine.Estado.STOPPED
        assert p.agora().indice == 0


def test_clicar_numa_frase_antes_do_play_move_sem_mentir_o_estado(tmp_path):
    """Seek com o player parado NAO pode fingir que esta carregando.

    A tela Leitor oferece clicar numa frase e trocar de capitulo antes de ele
    ter dado play. `_saltar` punha o estado em LOADING sem thread nenhuma
    rodando e sem dispositivo aberto: a barra dizia "carregando" pra sempre e
    nenhum som sairia nunca. O certo e mover o ponto de partida — o destaque
    anda na tela, e o `tocar()` seguinte comeca de la.
    """
    p, disp, _ = montar_player(tmp_path, livro([("para", 3)], [("para", 3)]))
    with p:
        p.ir_para_ord(4)
        assert p.estado is engine.Estado.IDLE, "parado continua parado"
        assert p.agora().pos.sentence_ord == 4, "o destaque tem que andar na tela"

        p.tocar()
        assert esperar(lambda: p.prerender.sintetizadas >= 2)
        assert ords(drenar_tudo(disp, blocos=10))[:2] == [4, 5]


def test_retomar_continua_de_onde_parou(tmp_path, doc):
    p, disp, _ = montar_player(tmp_path, doc)
    with p:
        p.tocar()
        assert esperar(lambda: p.prerender.sintetizadas >= len(p.trilha))
        antes = ords(np.concatenate([disp.bombear(1200) for _ in range(2)]))
        p.pausar()
        disp.bombear(4096)
        p.retomar()
        depois = ords(drenar_tudo(disp))
        assert antes + depois == [e.ord for e in p.trilha]


def test_pause_e_retoma_muitas_vezes_nao_perde_nem_repete_frase(tmp_path):
    """O criterio do M5 pede 50 ciclos. Aqui o que se prova e a invariante."""
    doc = livro([("para", 12)])
    p, disp, _ = montar_player(tmp_path, doc)
    with p:
        p.tocar()
        assert esperar(lambda: p.prerender.sintetizadas >= 12)
        ouvidos: list[int] = []
        for _ in range(50):
            for o in ords(disp.bombear(600)):
                if not ouvidos or ouvidos[-1] != o:
                    ouvidos.append(o)
            p.pausar()
            disp.bombear(256)
            p.retomar()
        ouvidos += [o for o in ords(drenar_tudo(disp)) if not ouvidos or ouvidos[-1] != o]
        assert ouvidos == list(range(12))


# --------------------------------------------------------------------------- #
#  Seek: a geracao
# --------------------------------------------------------------------------- #
def test_proxima_frase_pula_a_que_esta_TOCANDO_nao_a_que_o_feeder_prepara(tmp_path, doc):
    p, disp, _ = montar_player(tmp_path, doc)
    with p:
        p.tocar()
        assert esperar(lambda: p.prerender.sintetizadas >= len(p.trilha))
        disp.bombear(600)  # ord 0 saindo; o feeder ja esta la no fim do livro
        assert p.agora().pos.sentence_ord == 0
        p.proxima_frase()
        assert esperar(lambda: p.agora().ring_segundos > 0)
        assert ords(drenar_tudo(disp))[0] == 1


def test_frase_anterior_volta_uma(tmp_path, doc):
    p, disp, _ = montar_player(tmp_path, doc)
    with p:
        p.tocar()
        assert esperar(lambda: p.prerender.sintetizadas >= len(p.trilha))
        disp.bombear(1200 * 3)
        atual = p.agora().pos.sentence_ord
        p.frase_anterior()
        assert esperar(lambda: p.agora().ring_segundos > 0)
        assert ords(drenar_tudo(disp))[0] == atual - 1


def test_proximo_capitulo_vai_para_a_primeira_frase_dele(tmp_path, doc):
    p, disp, _ = montar_player(tmp_path, doc)
    with p:
        p.tocar()
        assert esperar(lambda: p.prerender.sintetizadas >= len(p.trilha))
        disp.bombear(600)
        p.proximo_capitulo()
        assert esperar(lambda: p.agora().ring_segundos > 0)
        assert ords(drenar_tudo(disp))[0] == 5  # cap. 2 comeca no ord 5
        assert p.agora().capitulo_humano == 2


def test_audio_ja_sintetizado_ANTES_do_seek_nao_vaza_depois_dele(tmp_path):
    """O defeito classico deste tipo de player, e o motivo do contador `_gen`.

    A frase 2 fica presa dentro do engine; o seek acontece com ela em voo. Sem
    a geracao, ela chegaria ao ring depois do salto e daria pra OUVIR a frase
    antiga tocando depois do pulo.
    """
    doc = livro([("para", 10)])
    sint = SintFalso(segurar_em=2)
    p, disp, _ = montar_player(tmp_path, doc, sint=sint, cfg=config(prerender=False))
    with p:
        p.tocar()
        assert sint.chegou.wait(5.0), "o feeder nao chegou na frase presa"
        p.ir_para_ord(7)
        sint.liberar.set()

        assert esperar(lambda: p.agora().ring_segundos > 0)
        ouvidos = ords(drenar_tudo(disp))
        assert ouvidos[0] == 7
        assert 2 not in ouvidos


def test_ir_para_ord_fora_da_trilha_cai_no_vizinho(tmp_path):
    doc = livro([("para", 2), ("caption", 1), ("para", 2)])
    p, disp, _ = montar_player(tmp_path, doc)
    with p:
        p.tocar()
        assert esperar(lambda: p.prerender.sintetizadas >= len(p.trilha))
        p.ir_para_ord(2)  # a legenda, que nao e falada
        assert esperar(lambda: p.agora().ring_segundos > 0)
        assert ords(drenar_tudo(disp))[0] == 1


# --------------------------------------------------------------------------- #
#  Cache: a segunda escuta e de graca
# --------------------------------------------------------------------------- #
def test_segunda_leitura_nao_sintetiza_nada(tmp_path, doc):
    p1, disp1, _ = montar_player(tmp_path, doc)
    with p1:
        p1.tocar()
        assert esperar(lambda: p1.prerender.sintetizadas >= len(p1.trilha))
        drenar_tudo(disp1)

    sint2 = SintFalso()
    p2, disp2, _ = montar_player(tmp_path, doc, sint=sint2)
    with p2:
        p2.tocar()
        assert esperar(lambda: p2.prerender.do_cache >= len(p2.trilha))
        saida = drenar_tudo(disp2)
        assert sint2.chamadas == [], "o modelo nem devia ter sido chamado"
        assert ords(saida) == [e.ord for e in p2.trilha]


def test_trocar_a_velocidade_troca_o_cache_e_nao_reabre_o_stream(tmp_path, doc):
    p, disp, sint = montar_player(tmp_path, doc)
    with p:
        p.tocar()
        assert esperar(lambda: p.agora().ring_segundos > 0)
        antes, taxa = p.prerender.cache.caminho, p.sample_rate

        assert p.mudar_velocidade(1.5) == 1.5
        assert p.prerender.cache.caminho != antes, "cada velocidade e um cache"
        assert sint.velocidade == 1.5
        assert p.sample_rate == taxa, "a taxa nao muda com a velocidade"
        assert disp.aberto, "trocar velocidade nao reabre o dispositivo"


def test_velocidade_prende_nos_passos_da_ui(tmp_path, doc):
    p, _disp, _ = montar_player(tmp_path, doc)
    with p:
        assert p.mudar_velocidade(1.31) == 1.25
        assert p.acelerar(1) == 1.5
        assert p.acelerar(-2) == 1.1
        assert p.mudar_velocidade(99.0) == 2.0  # nao inventa bucket novo


# --------------------------------------------------------------------------- #
#  Falha: uma frase ruim nao mata o livro; modelo faltando mata
# --------------------------------------------------------------------------- #
def test_frase_que_falha_e_pulada_e_a_leitura_segue(tmp_path):
    doc = livro([("para", 6)])
    p, disp, _ = montar_player(tmp_path, doc, sint=SintFalso(falhar_em=(3,)))
    with p:
        p.tocar()
        assert esperar(lambda: p.estado is engine.Estado.STOPPED or p.agora().ring_segundos > 0)
        ouvidos = ords(drenar_tudo(disp))
        assert ouvidos == [0, 1, 2, 4, 5]


def test_tts_indisponivel_para_o_player_com_erro_visivel(tmp_path):
    doc = livro([("para", 5)])
    p, _disp, _ = montar_player(
        tmp_path, doc, sint=SintFalso(indisponivel_em=(2,)), cfg=config(prerender=False)
    )
    with p:
        p.tocar()
        assert esperar(lambda: p.estado is engine.Estado.STOPPED)
        assert "modelo de voz" in p.erro


def test_a_latencia_do_seek_nao_conta_como_underrun(tmp_path):
    """Seek pra trecho ainda nao renderizado custa a sintese da 1a frase, e isso
    e o preco do seek — nao engasgo da leitura. Se os dois somassem no mesmo
    contador, o numero que responde "engasgou?" nao responderia mais nada."""
    doc = livro([("para", 40)])
    sint = SintFalso(segurar_em=30)
    p, disp, _ = montar_player(tmp_path, doc, sint=sint, cfg=config(prerender=False))
    with p:
        p.tocar()
        drenar_tudo(disp, blocos=5, n=1024)
        assert p.estado is engine.Estado.PLAYING or esperar(
            lambda: p.estado is engine.Estado.PLAYING
        )
        p.ir_para_ord(30)  # a frase presa: o ring fica vazio por um bom tempo
        assert sint.chegou.wait(5.0)
        drenar_tudo(disp, blocos=20, n=4096)
        assert p.estado is engine.Estado.LOADING
        assert p.agora().underruns == 0
        sint.liberar.set()


def test_underrun_nao_derruba_o_player(tmp_path):
    """Com a leitura JA estabelecida (PLAYING), faltar audio e o defeito que o
    contador existe pra pegar — e ainda assim nao pode levantar excecao nem
    parar o livro."""
    doc = livro([("para", 4)])
    sint = SintFalso(segurar_em=2)
    p, disp, _ = montar_player(tmp_path, doc, sint=sint, cfg=config(prerender=False))
    with p:
        p.tocar()
        assert sint.chegou.wait(5.0), "o feeder tinha que ter chegado na frase presa"
        disp.bombear(4096)  # consome as frases 0 e 1 e poe o player em PLAYING
        assert esperar(lambda: p.estado is engine.Estado.PLAYING)

        saida = disp.bombear(4096)  # agora o ring esta seco no meio da leitura
        assert np.allclose(saida, 0.0)
        assert p.agora().underruns >= 1

        sint.liberar.set()
        assert esperar(lambda: p.prerender.sintetizadas >= 4)
        assert ords(drenar_tudo(disp)) == [2, 3], "o player continua depois do buraco"


# --------------------------------------------------------------------------- #
#  Pre-render
# --------------------------------------------------------------------------- #
def montar_render(tmp_path, doc, cfg_pre, *, sint=None):
    sint = sint or SintFalso()
    trilha = position.montar(doc, Config().app.leitor)
    cache = CacheDeAudio(
        doc.book_id, chave_perfil="pre", sample_rate=TAXA, parser_versao=1, raiz=tmp_path
    )
    cache.preparar()
    return Renderizador(sint, cache, trilha, cfg_pre), trilha, sint


class CpuFixa:
    def __init__(self, valor):
        self.valor = valor

    def ler(self):
        return self.valor


def test_consultar_o_cache_nao_cria_arquivo_de_capitulo(tmp_path):
    """Visto numa rodada real da CLI: o worker abre todo capitulo da janela so
    pra perguntar "ja esta em cache?", e isso deixava `.pcm` de 0 byte na pasta
    dele — sujeira, e a poda contaria capitulo nunca renderizado como camada A."""
    doc = livro([("para", 1)], [("para", 1)], [("para", 1)])
    render, trilha, _ = montar_render(
        tmp_path, doc, Prerender(ativo=False, capitulos_a_frente=2, pausar_se_cpu_acima_de=100)
    )
    try:
        assert not render.em_cache(trilha[2])  # so consulta o capitulo 3
        assert not (render.cache.caminho / "cap0002.pcm").exists()
        render.obter(trilha[2])
        assert (render.cache.caminho / "cap0002.pcm").stat().st_size > 0
    finally:
        render.fechar()


def test_prerender_nao_passa_de_capitulos_a_frente(tmp_path):
    doc = livro([("para", 2)], [("para", 2)], [("para", 2)], [("para", 2)])
    render, trilha, _ = montar_render(
        tmp_path, doc, Prerender(ativo=True, capitulos_a_frente=1, pausar_se_cpu_acima_de=100)
    )
    render._medidor = CpuFixa(5.0)
    render.iniciar(0)
    try:
        assert esperar(lambda: render.estado == "em dia", 5.0)
        cacheados = {e.ord for e in trilha if render.em_cache(e)}
        # Capitulo atual (0) + 1 a frente (1) = ords 0..3. O 4 em diante nao.
        assert cacheados == {0, 1, 2, 3}
    finally:
        render.fechar()


def test_prerender_zero_a_frente_e_so_streaming(tmp_path):
    doc = livro([("para", 4)])
    render, _t, sint = montar_render(
        tmp_path, doc, Prerender(ativo=True, capitulos_a_frente=0, pausar_se_cpu_acima_de=100)
    )
    render.iniciar(0)
    try:
        assert not render.ligado
        time.sleep(0.2)
        assert sint.chamadas == [], "sem worker, nada corre na frente"
        assert render.estado == "so streaming"
    finally:
        render.fechar()


def test_prerender_se_pausa_sozinho_com_a_cpu_alta_e_volta_depois(tmp_path):
    """Ele abre o Blender: o app tem que sair da frente sem ninguem mandar."""
    doc = livro([("para", 6)])
    render, _t, sint = montar_render(
        tmp_path, doc, Prerender(ativo=True, capitulos_a_frente=2, pausar_se_cpu_acima_de=80)
    )
    render._medidor = CpuFixa(95.0)
    render.iniciar(0)
    try:
        assert esperar(lambda: render.estado.startswith("pausado"), 3.0)
        assert sint.chamadas == []

        render._medidor = CpuFixa(10.0)  # ele fechou o Blender
        assert esperar(lambda: render.estado == "em dia", 5.0)
        assert len(sint.chamadas) == 6
    finally:
        render.fechar()


def test_duas_threads_pedindo_a_mesma_frase_sintetizam_uma_vez_so(tmp_path):
    """E o caso real: o feeder alcanca o worker exatamente na mesma frase."""
    doc = livro([("para", 1)])
    render, trilha, sint = montar_render(
        tmp_path,
        doc,
        Prerender(ativo=False, capitulos_a_frente=2, pausar_se_cpu_acima_de=100),
        sint=SintFalso(atraso=0.15),
    )
    try:
        saidas = []
        threads = [
            threading.Thread(target=lambda: saidas.append(render.obter(trilha[0])))
            for _ in range(2)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)
        assert sint.chamadas == [0], "a segunda thread tinha que esperar, nao re-sintetizar"
        assert all(s is not None and len(s) > 0 for s in saidas)
    finally:
        render.fechar()


def test_mp3_do_capitulo_que_o_cursor_acabou_de_deixar(tmp_path):
    """Um capitulo so fica completo depois que o cursor passou por ele — logo
    olhar so da posicao pra frente nunca acha o que acabou de fechar. Foi o que
    aconteceu na leitura de ponta a ponta: o cap. 1, ja pronto, ficou sem MP3."""
    doc = livro([("para", 3)], [("para", 40)])
    render, trilha, _ = montar_render(
        tmp_path, doc, Prerender(ativo=True, capitulos_a_frente=2, pausar_se_cpu_acima_de=100)
    )
    render._medidor = CpuFixa(5.0)
    for etapa in trilha.do_capitulo(0):  # cap. 1 ja renderizado
        render.obter(etapa)
    render.iniciar(trilha.inicio_do_capitulo(1))  # o cursor JA saiu do cap. 1
    try:
        assert esperar(lambda: render.cache.tem_mp3(0), 15.0)
    finally:
        render.fechar()


def test_mp3_do_capitulo_sai_mesmo_com_o_worker_ainda_ocupado(tmp_path):
    """Regressao medida num teste de ponta a ponta: com a consolidacao so no
    ocioso, um livro de 6 capitulos nao produziu MP3 nenhum — o worker nunca
    fica em dia numa primeira leitura, e a camada B so chegaria no fim do livro.
    Aqui o capitulo 1 fecha enquanto ainda ha muito o que sintetizar adiante."""
    doc = livro([("para", 2)], [("para", 40)])
    render, _t, _s = montar_render(
        tmp_path, doc, Prerender(ativo=True, capitulos_a_frente=2, pausar_se_cpu_acima_de=100)
    )
    render._medidor = CpuFixa(5.0)
    render.iniciar(0)
    try:
        assert esperar(lambda: render.cache.tem_mp3(0), 15.0)
        assert not render.cache.tem_mp3(1), "o capitulo 2 ainda nem terminou"
    finally:
        render.fechar()


def test_prerender_monta_o_mp3_quando_o_capitulo_fica_completo(tmp_path):
    doc = livro([("para", 3)])
    render, _t, _s = montar_render(
        tmp_path, doc, Prerender(ativo=True, capitulos_a_frente=2, pausar_se_cpu_acima_de=100)
    )
    render._medidor = CpuFixa(5.0)
    render.iniciar(0)
    try:
        assert esperar(lambda: render.mp3_escritos >= 1, 10.0)
        assert render.cache.tem_mp3(0)
        # A camada A FICA: quem decide descartar e a poda por limite_gb, e a
        # 1a passada dela e justamente "PCM de capitulo que ja tem MP3".
        assert (render.cache.caminho / "cap0000.pcm").exists()
    finally:
        render.fechar()


def test_frase_que_sempre_falha_nao_prende_o_worker_para_sempre(tmp_path):
    doc = livro([("para", 4)])
    render, _t, sint = montar_render(
        tmp_path,
        doc,
        Prerender(ativo=True, capitulos_a_frente=2, pausar_se_cpu_acima_de=100),
        sint=SintFalso(falhar_em=(1,)),
    )
    render._medidor = CpuFixa(5.0)
    render.iniciar(0)
    try:
        assert esperar(lambda: render.estado == "em dia", 5.0)
        assert sint.chamadas.count(1) == 1, "tentou uma vez e desistiu"
        assert render.cache.tem_mp3(0), "capitulo com uma frase perdida ainda fecha"
    finally:
        render.fechar()


# --------------------------------------------------------------------------- #
#  O engasgo do audio tem que chegar ao LOG, nao so ao painel
# --------------------------------------------------------------------------- #
#
# Em 2026-09-25 ele relatou "quando ele ta lendo qualquer coisa, ele fica bem
# travado o app". O `aidiobook.log` do dia nao tinha UMA linha sobre audio:
# underrun era contado (no `Agora`, no painel do `play`) mas nunca registrado,
# ou seja, so existia pra quem estivesse olhando a tela naquele segundo. Ele
# esta a quilometros daqui e o log e o unico instrumento.
def test_underrun_no_meio_da_leitura_vira_linha_de_log(tmp_path, doc, caplog):
    p, _disp, _ = montar_player(tmp_path, doc)
    with p:
        p._ring.underruns = 7
        with caplog.at_level(logging.WARNING, logger="aidiobook.player.engine"):
            p._relatar_underruns()
    assert any("engasgou 7 vez" in r.getMessage() for r in caplog.records)


def test_a_linha_diz_o_RING_e_as_THREADS_pra_dar_pra_diagnosticar(tmp_path, doc, caplog):
    """"Algo deu errado" nao ajuda ninguem a distancia.

    Ring quase vazio = a sintese perdeu pro tempo real (mexer em threads);
    ring cheio = disco ou dispositivo. Sem os dois numeros na mesma linha nao
    da pra saber qual dos dois foi sem estar na frente da maquina.
    """
    p, _disp, _ = montar_player(tmp_path, doc)
    with p:
        p._ring.underruns = 1
        with caplog.at_level(logging.WARNING, logger="aidiobook.player.engine"):
            p._relatar_underruns()
    msg = caplog.records[-1].getMessage()
    assert "ring com" in msg
    assert "thread" in msg


def test_rajada_de_underrun_NAO_afoga_o_log(tmp_path, doc, caplog):
    """O contrapeso. Um buraco de 1 s sao dezenas de blocos faltando.

    Uma linha por bloco afogaria o arquivo exatamente como o aviso do
    fonemizador afogava (386 de 406 linhas do log dele). O vigia roda a 4 Hz:
    sem a trava, 40 linhas por buraco.
    """
    p, _disp, _ = montar_player(tmp_path, doc)
    with p, caplog.at_level(logging.WARNING, logger="aidiobook.player.engine"):
        for n in range(1, 41):
            p._ring.underruns = n
            p._relatar_underruns()
    engasgos = [r for r in caplog.records if "engasgou" in r.getMessage()]
    assert len(engasgos) == 1, f"{len(engasgos)} linhas para uma rajada so"


def test_sem_underrun_nenhum_o_log_fica_quieto(tmp_path, doc, caplog):
    p, _disp, _ = montar_player(tmp_path, doc)
    with p, caplog.at_level(logging.WARNING, logger="aidiobook.player.engine"):
        p._relatar_underruns()
    assert not [r for r in caplog.records if "engasgou" in r.getMessage()]


# --------------------------------------------------------------------------- #
#  A pronuncia tem que mudar o ENDERECO do audio, nao so o texto
# --------------------------------------------------------------------------- #
def _doc_falando(fala: str):
    """Um documento de uma frase, com o `speech` que eu quiser."""
    from aidiobook.ingest.base import Block, Chapter, Document, Sentence

    frase = Sentence(ord=0, text="o padrinho chegou", speech=fala, lang="pt", char_start=0)
    bloco = Block(idx=0, kind="para", text="o padrinho chegou", sentences=[frase], pagina=0)
    return Document(book_id="livro1", title="T", chapters=[Chapter(idx=0, title="c", blocks=[bloco])])


def test_mudar_a_pronuncia_muda_o_CAMINHO_do_cache_de_audio(tmp_path, monkeypatch):
    """O teste que falha contra o codigo antigo, e prende a LIGACAO.

    Metade do defeito da pronuncia era o cache de PARSE (ver
    `tests/test_ingest.py`). Esta e a outra metade: com o `speech` ja
    corrigido, um capitulo JA NARRADO continuaria tocando o PCM velho, porque
    o endereco dele e so o `ord` dentro de `{book_id}/{perfil}-p{versao}`.

    Testar `impressao_da_fala` sozinha NAO serve: ela passa verde mesmo com o
    `montar` ignorando o resultado dela. O que prende o defeito e o caminho que
    o `CacheDeAudio` acaba usando.
    """

    class PerfilFalso:
        sample_rate = TAXA

        def chave(self):
            return "perfil-fixo"

        def como_dict(self):
            return {}

    class SintFalsoMontar:
        sample_rate = TAXA

        def __init__(self, *a, **k):
            pass

        def escolher(self, _idioma):
            return type("E", (), {"velocidade": 1.0})()

        def perfil(self, _idiomas):
            return PerfilFalso()

        def fechar(self):
            pass

    from aidiobook.tts import registry as tts_reg

    monkeypatch.setattr(tts_reg, "Sintetizador", SintFalsoMontar)

    def caminho_para(fala):
        p = engine.montar(
            _doc_falando(fala),
            config(),
            book_id="livro1",
            raiz=tmp_path,
            dispositivo=engine.DispositivoNulo(automatico=False),
        )
        try:
            return p._render.cache.caminho
        finally:
            p.fechar()

    assert caminho_para("o padrinho chegou") != caminho_para("o Uatizapi chegou")


def test_a_mesma_fala_da_a_MESMA_chave():
    """O contrapeso: sem isto o cache nunca acertaria e ele re-narraria tudo
    a cada abertura — trocariamos "nao aplica" por "nunca reusa"."""
    a = engine.impressao_da_fala(_doc_falando("o padrinho chegou"))
    b = engine.impressao_da_fala(_doc_falando("o padrinho chegou"))
    assert a == b


def test_o_texto_da_TELA_nao_entra_na_chave_do_audio():
    """So o falado. Dois livros com o mesmo audio nao podem ter cache separado
    porque a grafia na tela difere — e o texto nem vai pro TTS."""
    from aidiobook.ingest.base import Block, Chapter, Document, Sentence

    def doc(texto_na_tela):
        f = Sentence(ord=0, text=texto_na_tela, speech="igual", lang="pt", char_start=0)
        b = Block(idx=0, kind="para", text=texto_na_tela, sentences=[f], pagina=0)
        return Document(book_id="x", title="T", chapters=[Chapter(idx=0, title="c", blocks=[b])])

    assert engine.impressao_da_fala(doc("Nietzsche")) == engine.impressao_da_fala(doc("Nietzche"))

# --------------------------------------------------------------------------- #
#  Ao voltar do pause: continuar ou recomecar a frase (pedido dele, 2026-10-03)
# --------------------------------------------------------------------------- #
def _com_retomada(tmp_path, doc, modo, apos_s=30):
    cfg = config()
    cfg.app.retomada.modo = modo
    cfg.app.retomada.apos_s = apos_s
    return montar_player(tmp_path, doc, cfg=cfg)


def _pausar_por(p, segundos):
    """Pausa e mente o relogio, em vez de dormir de verdade.

    `_pausado_desde` e `time.monotonic()`; recuar o valor e o jeito de testar
    "ficou 45 s pausado" sem o teste levar 45 s. E a unica coisa privada que
    estes testes tocam, e e o relogio — nao a logica sob teste.
    """
    p.pausar()
    p._pausado_desde -= segundos


def test_pausa_CURTA_continua_de_onde_parou(tmp_path, doc):
    """O caso que nao pode incomodar: tirar o fone e por de volta.

    Recomecar a frase numa pausa de dois segundos e pior do que nao recomecar —
    foi por isso que "sempre recomecar" nao virou o padrao.
    """
    p, disp, _ = _com_retomada(tmp_path, doc, "depois_de", apos_s=30)
    with p:
        p.tocar()
        assert esperar(lambda: p.agora().ring_segundos > 0)
        ouvido = ords(disp.bombear(8192))
        assert ouvido, "nada saiu antes do pause"
        _pausar_por(p, 5)
        p.retomar()
        assert esperar(lambda: p.estado is engine.Estado.PLAYING)
        depois = ords(drenar_tudo(disp))

    # Continuar quer dizer: a frase que estava tocando nao volta do inicio.
    assert depois[:1] != [ouvido[0]] or len(set(ouvido)) > 1, (
        "pausa curta nao pode rebobinar"
    )
    assert depois[0] >= ouvido[-1], f"andou pra tras: ouvido={ouvido[-3:]} depois={depois[:3]}"


def test_pausa_LONGA_recomeca_a_frase_do_inicio(tmp_path, doc):
    """O pedido do usuario: voltou depois de um tempo, ouve a frase inteira."""
    p, disp, _ = _com_retomada(tmp_path, doc, "depois_de", apos_s=30)
    with p:
        p.tocar()
        assert esperar(lambda: p.agora().ring_segundos > 0)
        disp.bombear(2048)
        tocando = p.agora().indice
        _pausar_por(p, 45)
        p.retomar()
        assert esperar(lambda: p.estado in (engine.Estado.PLAYING, engine.Estado.LOADING))
        assert esperar(lambda: p.agora().ring_segundos > 0)
        depois = ords(drenar_tudo(disp))

    esperado = p.trilha[tocando].frase.ord
    assert depois[0] == esperado, (
        f"a frase tinha que recomecar no ord {esperado}, saiu {depois[:3]}"
    )


def test_recomecar_usa_a_frase_do_ALTO_FALANTE_nao_a_do_feeder(tmp_path, doc):
    """A distincao que faz este recurso funcionar ou nao.

    O feeder vai ate 30 s na frente. Se o rebobinar usasse `_indice` (o cursor
    do feeder), voltar do pause saltaria o ouvinte PARA A FRENTE, pulando tudo
    que estava no ring — o oposto do pedido. Com o cache quente os dois nunca
    coincidem.
    """
    p, disp, _ = _com_retomada(tmp_path, doc, "reiniciar")
    with p:
        p.tocar()
        assert esperar(lambda: p.agora().ring_segundos > 0)
        disp.bombear(2048)
        audivel, feeder = p.agora().indice, p._indice
        _pausar_por(p, 1)
        p.retomar()
        assert esperar(lambda: p.agora().ring_segundos > 0)
        depois = ords(drenar_tudo(disp))

    assert depois[0] == p.trilha[audivel].frase.ord
    # O cursor do feeder pode ter passado do fim (livro curto, cache quente) —
    # o que ja prova a diferenca entre os dois indices.
    if audivel < feeder < len(p.trilha):
        assert depois[0] != p.trilha[feeder].frase.ord, "rebobinou pelo cursor do feeder"
    assert feeder > audivel, (
        "o feeder nao chegou a adiantar; sem isso este teste nao discrimina nada"
    )


def test_modo_continuar_NUNCA_recomeca_nem_depois_de_muito_tempo(tmp_path, doc):
    """Contrapeso: quem escolheu "continuar" tem que ficar como era antes."""
    p, disp, _ = _com_retomada(tmp_path, doc, "continuar")
    with p:
        p.tocar()
        assert esperar(lambda: p.agora().ring_segundos > 0)
        antes = ords(disp.bombear(8192))
        _pausar_por(p, 3600)
        p.retomar()
        assert esperar(lambda: p.estado is engine.Estado.PLAYING)
        depois = ords(drenar_tudo(disp))

    assert depois[0] >= antes[-1], "o modo continuar rebobinou"


def test_modo_reiniciar_recomeca_mesmo_na_pausa_de_um_segundo(tmp_path, doc):
    p, disp, _ = _com_retomada(tmp_path, doc, "reiniciar")
    with p:
        p.tocar()
        assert esperar(lambda: p.agora().ring_segundos > 0)
        disp.bombear(2048)
        tocando = p.agora().indice
        _pausar_por(p, 1)
        p.retomar()
        assert esperar(lambda: p.agora().ring_segundos > 0)
        depois = ords(drenar_tudo(disp))

    assert depois[0] == p.trilha[tocando].frase.ord


def test_recomecar_volta_para_LOADING_e_nao_conta_underrun(tmp_path, doc):
    """Licao 19: latencia de seek nao e engasgo, e o contador tem que saber.

    Rebobinar esvazia o ring. Dizer PLAYING nesse instante faria a espera pela
    primeira frase entrar no contador de underrun — o numero que existe pra
    responder "a leitura engasgou?" passaria a responder outra pergunta.
    """
    p, disp, _ = _com_retomada(tmp_path, doc, "reiniciar")
    with p:
        p.tocar()
        assert esperar(lambda: p.agora().ring_segundos > 0)
        disp.bombear(2048)
        _pausar_por(p, 1)
        p.retomar()
        assert p.estado is engine.Estado.LOADING, (
            "depois de rebobinar o estado e LOADING, nao PLAYING"
        )
        assert esperar(lambda: p.agora().ring_segundos > 0)
        drenar_tudo(disp)
        assert p.agora().underruns == 0
