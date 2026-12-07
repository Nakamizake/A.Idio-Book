"""A trilha: ordem de leitura, enderecamento e resgate.

Logica pura — nenhum destes testes carrega modelo, abre audio ou le PDF. E a
regra do projeto (`pyproject.toml`): `position` e `ringbuffer` sao logica e tem
que rodar headless.
"""

from __future__ import annotations

import pytest

from aidiobook.ingest.base import Block, Chapter, Document, Sentence
from aidiobook.player import position
from aidiobook.settings import Leitor


def frase(ord_, texto, lang="pt"):
    return Sentence(ord=ord_, text=texto, speech=texto, lang=lang, char_start=0)


def livro(*capitulos):
    """`livro([(kind, [textos]), ...], ...)` -> Document com `ord` global denso."""
    proximo = 0
    caps = []
    for c, blocos in enumerate(capitulos):
        montados = []
        for b, (kind, textos) in enumerate(blocos):
            frases = []
            for texto in textos:
                frases.append(frase(proximo, texto))
                proximo += 1
            montados.append(Block(idx=b, kind=kind, text=" ".join(textos), sentences=frases))
        caps.append(Chapter(idx=c, title=f"Capitulo {c + 1}", blocks=montados))
    return Document(book_id="x", title="Livro", chapters=caps)


LEITOR = Leitor(pular_legendas=True, pausa_entre_frases_ms=120, pausa_entre_paragrafos_ms=400)


@pytest.fixture
def doc():
    return livro(
        [("para", ["Um.", "Dois."]), ("caption", ["Figura 1"]), ("para", ["Tres."])],
        [("para", ["Quatro.", "Cinco."])],
    )


# --------------------------------------------------------------------------- #
#  Montagem
# --------------------------------------------------------------------------- #
def test_trilha_segue_a_ordem_de_leitura(doc):
    t = position.montar(doc, LEITOR)
    assert [e.frase.text for e in t] == ["Um.", "Dois.", "Tres.", "Quatro.", "Cinco."]
    assert [e.ord for e in t] == sorted(e.ord for e in t)


def test_caption_sai_da_trilha_quando_pular_legendas(doc):
    com = position.montar(doc, Leitor(pular_legendas=False))
    sem = position.montar(doc, Leitor(pular_legendas=True))
    assert "Figura 1" in [e.frase.text for e in com]
    assert "Figura 1" not in [e.frase.text for e in sem]
    # O `ord` da legenda continua existindo no documento — ele so nao e falado.
    assert len(com) == len(sem) + 1


def test_pausa_longa_so_na_ultima_frase_do_bloco(doc):
    t = position.montar(doc, LEITOR)
    pausas = [e.pausa_ms for e in t]
    # "Um." e frase do meio do bloco; "Dois." fecha o paragrafo.
    assert pausas[:2] == [120, 400]
    # Bloco de uma frase so: ela e a ultima, entao leva a pausa de paragrafo.
    assert pausas[2] == 400


def test_ord_da_trilha_tem_buraco_e_por_isso_nao_e_indice(doc):
    t = position.montar(doc, LEITOR)
    # A legenda (ord 2) saiu: o indice 2 da trilha e o ord 3.
    assert t[2].ord == 3
    assert t.indice_de_ord(2) is None


def test_passos_saem_no_formato_do_audiocache(doc):
    t = position.montar(doc, LEITOR)
    passos = t.passos(0)
    assert [p.ord for p in passos] == [0, 1, 3]
    assert passos[-1].pausa_ms == 400


def test_trilha_vazia_nao_quebra():
    t = position.montar(Document(book_id="x", title="vazio"), LEITOR)
    assert t.vazia
    assert len(t) == 0
    assert t.percentual(0) == 0.0
    assert t.indice_mais_proximo(99) == 0
    assert t.capitulo_seguinte(0) is None
    assert t.capitulo_anterior(0) is None
    assert position.reencontrar(t, "qualquer coisa") is None


# --------------------------------------------------------------------------- #
#  Enderecamento
# --------------------------------------------------------------------------- #
def test_indice_de_ord_e_exato(doc):
    t = position.montar(doc, LEITOR)
    for i, etapa in enumerate(t):
        assert t.indice_de_ord(etapa.ord) == i


def test_indice_mais_proximo_cai_no_vizinho(doc):
    t = position.montar(doc, LEITOR)
    # ord 2 e a legenda, que nao esta na trilha: cai no 1 (distancia 1, empate
    # resolvido pra tras, que e o comportamento deterministico documentado).
    assert t[t.indice_mais_proximo(2)].ord == 1
    assert t[t.indice_mais_proximo(-5)].ord == 0
    assert t[t.indice_mais_proximo(9999)].ord == 5


def test_posicao_carrega_capitulo_bloco_e_frase(doc):
    t = position.montar(doc, LEITOR)
    p = t.posicao(3)  # primeira frase do capitulo 2 (a legenda comeu o ord 2)
    assert (p.chapter_idx, p.block_idx, p.sentence_idx, p.sentence_ord) == (1, 0, 0, 4)


def test_percentual_anda_com_o_texto_e_nao_com_a_contagem_de_frases():
    doc = livro([("para", ["curta.", "uma frase bem mais longa que a outra." * 3])])
    t = position.montar(doc, LEITOR)
    assert t.percentual(0) == 0.0
    # Depois da frase curta ainda falta quase tudo — o que nao aconteceria se a
    # conta fosse "1 de 2 frases = 50%".
    assert t.percentual(1) < 0.15


def test_percentual_no_capitulo_recomeca_a_cada_capitulo():
    """A barra do player (2026-12-07) e do capitulo: zera ao entrar num
    capitulo novo, mesmo no meio do livro, e anda pelo texto dele."""
    doc = livro(
        [("para", ["Um dois tres.", "Quatro cinco seis."])],
        [("caption", ["So legenda"])],  # capitulo sem nada falavel: some da fita
        [("para", ["Sete oito.", "Nove dez onze doze treze."])],
    )
    t = position.montar(doc, LEITOR)
    assert [t[i].capitulo for i in range(len(t))] == [0, 0, 2, 2]
    assert t.percentual_no_capitulo(0) == 0.0
    assert 0.3 < t.percentual_no_capitulo(1) < 0.6
    # O livro ja andou metade, o capitulo recomeca do zero.
    assert t.percentual(2) > 0.4
    assert t.percentual_no_capitulo(2) == 0.0
    # Pela conta de caracteres: a frase curta anda pouco do capitulo.
    assert t.percentual_no_capitulo(3) < 0.4


def test_percentual_no_capitulo_aguenta_trilha_vazia_e_indice_fora():
    t = position.montar(livro([("caption", ["So legenda"])]), LEITOR)
    assert t.vazia
    assert t.percentual_no_capitulo(0) == 0.0
    t = position.montar(livro([("para", ["Um.", "Dois."])]), LEITOR)
    assert t.percentual_no_capitulo(99) == t.percentual_no_capitulo(1)


# --------------------------------------------------------------------------- #
#  Navegacao por capitulo
# --------------------------------------------------------------------------- #
def test_capitulo_seguinte_pula_capitulo_sem_nada_falavel():
    doc = livro(
        [("para", ["Um."])],
        [("caption", ["So legenda"])],  # capitulo inteiro cala com pular_legendas
        [("para", ["Tres."])],
    )
    t = position.montar(doc, LEITOR)
    assert t.capitulos == (0, 2)
    assert t[t.capitulo_seguinte(0)].capitulo == 2
    assert t.capitulo_seguinte(1) is None  # ja esta no ultimo


def test_capitulo_anterior_volta_ao_comeco_do_atual_se_ja_andou():
    doc = livro([("para", ["a.", "b."])], [("para", ["c.", "d.", "e.", "f.", "g."])])
    t = position.montar(doc, LEITOR)
    inicio_cap2 = t.inicio_do_capitulo(1)
    # Longe do inicio do capitulo 2 -> volta pro inicio DELE.
    assert t.capitulo_anterior(inicio_cap2 + 4) == inicio_cap2
    # Acabou de entrar no capitulo 2 -> vai pro capitulo 1.
    assert t.capitulo_anterior(inicio_cap2) == 0


# --------------------------------------------------------------------------- #
#  Resgate pela frase salva
# --------------------------------------------------------------------------- #
def test_reencontrar_ignora_acento_caixa_e_pontuacao():
    doc = livro([("para", ["Nada.", "Ele saiu à noite, sozinho.", "Fim."])])
    t = position.montar(doc, LEITOR)
    assert position.reencontrar(t, "ele saiu a noite sozinho") == 1


def test_reencontrar_prefere_a_ocorrencia_mais_proxima():
    doc = livro([("para", ["— Sim.", "a", "b", "c", "d", "— Sim.", "e"])])
    t = position.montar(doc, LEITOR)
    # A mesma frase existe no indice 0 e no 5. Salvo perto do fim, tem que
    # achar a do fim — varrer do comeco perderia o lugar num livro de 10 h.
    assert position.reencontrar(t, "— Sim.", perto_de=6) == 5
    assert position.reencontrar(t, "— Sim.", perto_de=0) == 0


def test_reencontrar_devolve_none_quando_a_frase_sumiu():
    doc = livro([("para", ["Um.", "Dois."])])
    t = position.montar(doc, LEITOR)
    assert position.reencontrar(t, "essa frase nao existe no livro") is None
    assert position.reencontrar(t, "") is None
