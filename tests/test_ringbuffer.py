"""O ring: contrato assimetrico (produtor espera, consumidor nunca) e geracao.

Sem alto-falante e sem thread de audio: quem drena aqui e o proprio teste, que e
exatamente o que o callback do PortAudio faria.
"""

from __future__ import annotations

import threading
import time

import numpy as np
import pytest

from aidiobook.player.ringbuffer import Bloco, RingBuffer


def onda(n, valor=0.5):
    """Bloco de valor constante: da pra identificar de qual frase e cada amostra."""
    return np.full(n, valor, dtype=np.float32)


@pytest.fixture
def ring():
    return RingBuffer(1000)


# --------------------------------------------------------------------------- #
#  Ida e volta
# --------------------------------------------------------------------------- #
def test_o_que_entra_sai_igual(ring):
    dados = np.linspace(-1, 1, 300, dtype=np.float32)
    assert ring.por(Bloco(ord=7, audio=dados, geracao=ring.geracao))
    saida = ring.drenar(300)
    assert np.allclose(saida, dados)
    assert ring.ord_saindo == 7


def test_drenar_atravessa_blocos_mantendo_a_ordem(ring):
    g = ring.geracao
    for i, valor in enumerate((0.1, 0.2, 0.3)):
        ring.por(Bloco(ord=i, audio=onda(100, valor), geracao=g))
    saida = ring.drenar(300)
    assert np.allclose(saida[:100], 0.1)
    assert np.allclose(saida[100:200], 0.2)
    assert np.allclose(saida[200:], 0.3)
    assert ring.ord_saindo == 2


def test_drenar_devolve_sempre_o_tamanho_pedido(ring):
    ring.por(Bloco(ord=0, audio=onda(10), geracao=ring.geracao))
    saida = ring.drenar(64)
    assert len(saida) == 64
    assert saida.dtype == np.float32
    assert np.allclose(saida[10:], 0.0)  # o resto e silencio, nao lixo


def test_bloco_parcialmente_drenado_continua_de_onde_parou(ring):
    ring.por(Bloco(ord=3, audio=np.arange(100, dtype=np.float32), geracao=ring.geracao))
    a = ring.drenar(40)
    b = ring.drenar(60)
    assert np.allclose(np.concatenate([a, b]), np.arange(100))


# --------------------------------------------------------------------------- #
#  Underrun: a regra "zeros e segue"
# --------------------------------------------------------------------------- #
def test_underrun_conta_e_nao_levanta(ring):
    ring.drenar(128)
    assert ring.underruns == 1


def test_no_fim_do_livro_faltar_audio_nao_e_underrun(ring):
    ring.marcar_fim(ring.geracao)
    ring.drenar(128)
    assert ring.underruns == 0
    assert ring.terminou


def test_terminou_exige_fim_E_ring_vazio(ring):
    ring.por(Bloco(ord=0, audio=onda(50), geracao=ring.geracao))
    ring.marcar_fim(ring.geracao)
    assert not ring.terminou
    ring.drenar(50)
    assert ring.terminou


# --------------------------------------------------------------------------- #
#  Limite e bloqueio do produtor
# --------------------------------------------------------------------------- #
def test_produtor_bloqueia_quando_cheio_e_destrava_ao_drenar(ring):
    g = ring.geracao
    ring.por(Bloco(ord=0, audio=onda(900), geracao=g))
    entrou = []

    def empurrar():
        entrou.append(ring.por(Bloco(ord=1, audio=onda(500), geracao=g)))

    t = threading.Thread(target=empurrar)
    t.start()
    time.sleep(0.05)
    assert not entrou, "deveria estar esperando: 900 + 500 > 1000"

    ring.drenar(900)
    t.join(timeout=2)
    assert entrou == [True]


def test_bloco_maior_que_a_capacidade_entra_se_o_ring_estiver_vazio(ring):
    # Uma frase de 40 s num ring de 30 s nao pode travar o feeder pra sempre.
    assert ring.por(Bloco(ord=0, audio=onda(5000), geracao=ring.geracao), timeout=0.2)
    assert ring.amostras == 5000


def test_por_desiste_no_timeout(ring):
    g = ring.geracao
    ring.por(Bloco(ord=0, audio=onda(900), geracao=g))
    inicio = time.monotonic()
    assert not ring.por(Bloco(ord=1, audio=onda(500), geracao=g), timeout=0.1)
    assert time.monotonic() - inicio >= 0.09


# --------------------------------------------------------------------------- #
#  Geracao: o detalhe que faz o seek nao vazar
# --------------------------------------------------------------------------- #
def test_limpar_vira_a_geracao_e_esvazia(ring):
    ring.por(Bloco(ord=0, audio=onda(200), geracao=ring.geracao))
    nova = ring.limpar()
    assert nova == ring.geracao != 0
    assert ring.amostras == 0
    assert ring.ord_saindo is None


def test_bloco_de_geracao_vencida_e_recusado(ring):
    velha = ring.geracao
    ring.limpar()
    # E o caso real: a frase ja estava sintetizada quando o seek aconteceu.
    assert not ring.por(Bloco(ord=0, audio=onda(10), geracao=velha))
    assert ring.amostras == 0


def test_produtor_bloqueado_acorda_no_seek_e_descarta(ring):
    """O caso que se esquece: a thread estava PARADA quando o mundo mudou."""
    g = ring.geracao
    ring.por(Bloco(ord=0, audio=onda(900), geracao=g))
    resultado = []

    def empurrar():
        resultado.append(ring.por(Bloco(ord=1, audio=onda(500), geracao=g)))

    t = threading.Thread(target=empurrar)
    t.start()
    time.sleep(0.05)
    ring.limpar()
    t.join(timeout=2)
    assert resultado == [False]
    assert ring.amostras == 0


def test_marcar_fim_de_geracao_vencida_e_ignorado(ring):
    velha = ring.geracao
    ring.limpar()
    ring.marcar_fim(velha)
    assert not ring.terminou


# --------------------------------------------------------------------------- #
#  Fechar / reabrir
# --------------------------------------------------------------------------- #
def test_fechar_acorda_o_produtor(ring):
    g = ring.geracao
    ring.por(Bloco(ord=0, audio=onda(900), geracao=g))
    resultado = []
    t = threading.Thread(
        target=lambda: resultado.append(ring.por(Bloco(ord=1, audio=onda(500), geracao=g)))
    )
    t.start()
    time.sleep(0.05)
    ring.fechar()
    t.join(timeout=2)
    assert resultado == [False]


def test_reabrir_deixa_tocar_de_novo(ring):
    ring.fechar()
    assert not ring.por(Bloco(ord=0, audio=onda(10), geracao=ring.geracao))
    ring.reabrir()
    assert ring.por(Bloco(ord=0, audio=onda(10), geracao=ring.geracao))


def test_ord_saindo_e_o_que_toca_e_nao_o_que_foi_enfileirado(ring):
    """A posicao vem do callback: enfileirar 3 frases nao pode adiantar a UI."""
    g = ring.geracao
    for i in range(3):
        ring.por(Bloco(ord=i, audio=onda(100, 0.1 * (i + 1)), geracao=g))
    assert ring.ord_saindo is None  # nada saiu ainda
    ring.drenar(50)
    assert ring.ord_saindo == 0
    ring.drenar(150)
    assert ring.ord_saindo == 1


# --------------------------------------------------------------------------- #
#  Quem esta na frente da fila (o destaque da UI antes da 1a amostra sair)
# --------------------------------------------------------------------------- #
def test_ord_na_frente_e_a_proxima_a_tocar(ring):
    g = ring.geracao
    ring.por(Bloco(ord=10, audio=onda(100), geracao=g))
    ring.por(Bloco(ord=11, audio=onda(100), geracao=g))
    assert ring.ord_saindo is None  # nada saiu ainda
    assert ring.ord_na_frente == 10  # mas ja se sabe qual vai sair


def test_ord_na_frente_anda_junto_com_o_consumo(ring):
    g = ring.geracao
    ring.por(Bloco(ord=10, audio=onda(100), geracao=g))
    ring.por(Bloco(ord=11, audio=onda(100), geracao=g))
    ring.drenar(100)
    assert (ring.ord_saindo, ring.ord_na_frente) == (10, 11)


def test_ring_vazio_nao_tem_frente(ring):
    assert ring.ord_na_frente is None
    ring.por(Bloco(ord=1, audio=onda(50), geracao=ring.geracao))
    ring.drenar(50)
    assert ring.ord_na_frente is None


def test_com_o_ring_cheio_a_frente_nao_pula_pro_fim(ring):
    """O defeito real: cache quente enche o ring inteiro antes da 1a amostra
    sair, e o destaque da UI abria na ULTIMA frase do capitulo."""
    g = ring.geracao
    for o in range(9):
        ring.por(Bloco(ord=o, audio=onda(100), geracao=g))
    assert ring.ord_na_frente == 0
