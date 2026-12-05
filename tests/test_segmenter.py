"""Testes do `ingest/segmenter.py`.

O defeito que estes testes travam nao aparece lendo com os olhos: aparece
depois de 40 minutos ouvindo. Cada frase e uma chamada de TTS com pausa entre
elas, entao picar "Dr." de "Mendes" vira gagueira audivel.
"""

from __future__ import annotations

import pytest

from aidiobook.ingest import segmenter


def textos(texto: str) -> list[str]:
    return [t for _inicio, t in segmenter.segmentar(texto)]


# --------------------------------------------------------------------------- #
#  O basico
# --------------------------------------------------------------------------- #
def test_tres_frases_simples():
    assert textos("Ele chegou. Ela saiu. Ninguem viu.") == [
        "Ele chegou.",
        "Ela saiu.",
        "Ninguem viu.",
    ]


def test_interrogacao_e_exclamacao_terminam_frase():
    assert len(textos("Quem esta ai? Ninguem! Melhor assim.")) == 3


def test_texto_vazio_nao_gera_frase():
    assert segmentar_vazio("") == []
    assert segmentar_vazio("   \n  ") == []


def segmentar_vazio(t: str) -> list:
    return segmenter.segmentar(t)


# --------------------------------------------------------------------------- #
#  Os casos que um `split('.')` estraga
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "texto",
    [
        "O Dr. Mendes chegou cedo naquele dia.",
        "A Sra. Oliveira nao estava em casa.",
        "Leve pao, leite, etc. e volte logo.",
        "Ver cap. 4 para a explicacao completa.",
        "O autor cita J. R. R. Tolkien nesse trecho.",
    ],
)
def test_abreviacao_nao_pica_a_frase(texto):
    assert textos(texto) == [texto]


def test_reticencia_nao_vira_tres_frases():
    """Um `split` ingenuo devolve "Ele hesitou", "", "" e ".." — quatro chamadas
    de TTS onde deveria haver uma pausa."""
    assert textos("Ele hesitou... Depois falou.") == ["Ele hesitou...", "Depois falou."]


def test_ponto_seguido_de_minuscula_nao_termina_frase():
    """Minuscula depois de ponto e quase sempre abreviacao que escapou da lista.
    Preferimos juntar demais a picar: pausa faltando incomoda menos que gagueira.
    """
    assert textos("Chegou as 3 p. da tarde e saiu.") == ["Chegou as 3 p. da tarde e saiu."]


def test_aspas_de_fechamento_ficam_com_a_frase():
    frases = textos('— Nao vou. — disse ela. "E ponto final." Ele calou.')
    assert any(f.endswith('"') for f in frases)


# --------------------------------------------------------------------------- #
#  char_start: o contrato do destaque da UI
# --------------------------------------------------------------------------- #
def test_char_start_indexa_o_texto_original_sem_ajuste():
    """E o contrato do highlight: `texto[inicio:inicio+len(frase)] == frase`.

    Por isso a segmentacao FATIA e nunca reconstroi. Qualquer `" ".join()` no
    meio do caminho desalinharia o destaque em cima da palavra errada.
    """
    texto = "Primeira frase aqui. Segunda frase ali! E a terceira, enfim."
    for inicio, frase in segmenter.segmentar(texto):
        assert texto[inicio : inicio + len(frase)] == frase


def test_char_start_sobrevive_a_espaco_duplo():
    texto = "Uma frase.   Outra frase depois de tres espacos."
    for inicio, frase in segmenter.segmentar(texto):
        assert texto[inicio : inicio + len(frase)] == frase


# --------------------------------------------------------------------------- #
#  Frase longa demais
# --------------------------------------------------------------------------- #
def test_frase_gigante_e_cortada_na_pontuacao():
    """Nao e estetica: e latencia. Uma frase de 1.200 chars sao ~40 s de audio
    que precisam sair inteiros antes do primeiro som — com o Kokoro a RTF 0,63,
    sao ~25 s de silencio depois do play.
    """
    pedaco = "e entao ele caminhou mais um pouco pela estrada de terra batida, "
    frase = "Ele saiu de casa, " + pedaco * 12 + "e finalmente parou."
    assert len(frase) > segmenter.MAX_CHARS

    partes = textos(frase)
    assert len(partes) > 1
    assert all(len(p) <= segmenter.MAX_CHARS for p in partes)
    # Nada some no corte.
    assert "".join(partes).replace(" ", "") == frase.replace(" ", "")


def test_frase_longa_sem_pontuacao_interna_passa_inteira():
    """Cortar no meio de uma palavra seria pior que a latencia. Sem virgula
    nenhuma, a frase passa como esta — e o caso e raro (lista de nomes)."""
    frase = "palavra " * 80
    partes = textos(frase.strip())
    assert len(partes) == 1


def test_corte_de_frase_longa_preserva_char_start():
    pedaco = "e entao ele caminhou mais um pouco pela estrada de terra batida, "
    texto = "Ele saiu de casa, " + pedaco * 12 + "e finalmente parou."
    for inicio, frase in segmenter.segmentar(texto):
        assert texto[inicio : inicio + len(frase)] == frase


def test_corte_cai_perto_do_meio_e_nao_na_primeira_virgula():
    """Cortar na primeira virgula deixa um pedaco minusculo seguido de outro
    gigante — o problema de latencia de novo, so que disfarcado."""
    pedaco = "mais um trecho de texto para encher a frase toda, "
    texto = "Comeco curto, " + pedaco * 12 + "e o fim."
    partes = textos(texto)
    assert min(len(p) for p in partes) >= segmenter.MIN_PEDACO


# --------------------------------------------------------------------------- #
#  Custo: bloco unico e gigante
# --------------------------------------------------------------------------- #
def test_janela_nao_muda_o_que_ja_era_abreviacao():
    """A janela e otimizacao, entao o resultado tem que ser identico.

    O risco de olhar so 40 caracteres pra tras seria cortar uma palavra longa
    ao meio e passar a ver abreviacao onde nao ha (ou deixar de ver onde ha)."""
    longa = "eletroencefalografista" * 3  # 66 chars, maior que a janela
    assert len(textos(f"Ele viu o Dr. Mendes. {longa}. Depois saiu.")) == 2
    assert len(textos(f"{longa} chegou. E foi embora.")) == 2


def test_bloco_gigante_sem_paragrafo_e_linear_e_nao_quadratico():
    """Um `.txt` sem uma linha em branco chega aqui como UM bloco.

    Antes da janela, cada candidato a fim de frase copiava o prefixo inteiro do
    bloco — quadratico no tamanho. Nao da pra afirmar tempo absoluto num teste
    (a maquina de CI varia), mas da pra afirmar a FORMA: dobrar a entrada tem
    que dobrar o custo, nao quadruplicar. Com folga de 2,5x pra ruido de
    medicao, o quadratico (4x) ainda estoura e o linear passa.

    ## Por que GC desligado e melhor-de-N

    A versao anterior media uma vez cada, com o coletor ligado, e por isso
    media a coisa errada: `segmentar` num bloco de 250 KB aloca muito objeto
    pequeno, e quando uma coleta de geracao 2 caia dentro da medicao grande a
    razao ia a 5,5x. Passava ou falhava conforme QUE MAIS a suite tivesse
    importado antes — um `import` novo em outro arquivo de teste derrubava
    este, e o codigo do segmenter nem estava no caminho. Medido na mao, com o
    coletor desligado: 7,5 ms e 15,0 ms, razao 2,00x.

    Melhor-de-N e nao media pelo mesmo motivo: o piso e a unica estatistica
    estavel numa maquina compartilhada — ruido so soma tempo, nunca subtrai.
    """
    import gc
    import time

    frase = "Ele caminhou pela estrada de terra batida ate o fim da tarde. "
    pequeno, grande = frase * 2000, frase * 4000

    def cronometrar(texto: str, repeticoes: int = 5) -> float:
        melhor = float("inf")
        for _ in range(repeticoes):
            gc.disable()
            try:
                t = time.perf_counter()
                segmenter.segmentar(texto)
                melhor = min(melhor, time.perf_counter() - t)
            finally:
                gc.enable()
        return melhor

    cronometrar(pequeno, 1)  # aquece: primeira chamada paga import/regex cache
    t1 = max(cronometrar(pequeno), 1e-4)
    t2 = cronometrar(grande)
    assert t2 / t1 < 2.5, f"crescimento {t2 / t1:.1f}x ao dobrar a entrada"
