"""Testes do `ingest/cleaner.py` — as nove heuristicas, uma a uma.

Nenhum destes testes abre um PDF. Foi pra isso que o `cleaner` recebe `Linha`
em vez de `fitz.Page`: a heuristica que decide se "co-" junta com "racao" cabe
em tres linhas escritas a mao, e heuristica com teste barato e heuristica que
alguem ainda conserta daqui a seis meses.
"""

from __future__ import annotations

import pytest

from aidiobook.ingest import cleaner
from aidiobook.ingest.base import Linha

LARGURA = 400.0
ALTURA_LINHA = 12.0

# Corpo de texto que muda de PALAVRA a cada linha, nao so de numero. Precisa ser
# assim: a assinatura de recorrencia troca digito por `#`, entao "corpo da
# pagina 3" e "corpo da pagina 4" sao a MESMA assinatura — um corpo sintetico
# numerado seria descartado como cabecalho e o teste mediria a coisa errada.
PALAVRAS = (
    "a chuva batia nas vidracas", "o corredor estava as escuras",
    "ninguem respondeu ao chamado", "a porta rangeu devagar",
    "havia poeira sobre a mesa", "o relogio parou as tres",
    "o vento entrou pela janela", "alguem tossiu no andar de cima",
    "as tabuas do assoalho cederam", "a lampada piscou duas vezes",
    "o gato sumiu no jardim", "a carta continuava lacrada",
    "o retrato encarava a sala", "a escada levava ao sotao",
)


def linha(texto: str, *, pagina: int = 0, y: float = 0.0, x0: float = 50.0,
          x1: float | None = None, tamanho: float = 10.0) -> Linha:
    """Uma linha de corpo normal. `x1` default = linha de largura cheia."""
    return Linha(
        texto=texto,
        pagina=pagina,
        x0=x0,
        y0=y,
        x1=LARGURA if x1 is None else x1,
        y1=y + ALTURA_LINHA,
        tamanho=tamanho,
    )


def corpo(textos: list[str], *, pagina: int = 0, y0: float = 0.0) -> list[Linha]:
    """Varias linhas empilhadas, todas de largura cheia (paragrafo justificado)."""
    return [
        linha(t, pagina=pagina, y=y0 + i * ALTURA_LINHA) for i, t in enumerate(textos)
    ]


# --------------------------------------------------------------------------- #
#  Unicode
# --------------------------------------------------------------------------- #
def test_ligadura_e_desfeita():
    assert cleaner.normalizar_unicode("a ﬁcha ﬂutua") == "a ficha flutua"


def test_soft_hyphen_some():
    """Ele e INVISIVEL na tela e virava "co- racao" na fala."""
    assert cleaner.normalizar_unicode("co­racao") == "coracao"


def test_aspas_curvas_viram_retas():
    assert cleaner.normalizar_unicode("“bom dia”") == '"bom dia"'


def test_travessao_sobrevive():
    """Em portugues o travessao ABRE FALA. Trocar por hifen apaga o sinal que o
    refluxo e o segmenter usam pra reconhecer dialogo."""
    assert "—" in cleaner.normalizar_unicode("— Bom dia, disse ele.")


# --------------------------------------------------------------------------- #
#  Numero de pagina
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("texto", ["47", " 47 ", "- 47 -", "— 128 —", "xiv", "XIV", "[12]"])
def test_numero_de_pagina_isolado_e_descartado(texto):
    assert cleaner.e_numero_de_pagina(texto)


@pytest.mark.parametrize("texto", ["47 anos depois", "Capitulo 3", "A Casa Vazia"])
def test_texto_com_numero_nao_parece_numero_de_pagina(texto):
    assert not cleaner.e_numero_de_pagina(texto)


def test_titulo_de_capitulo_que_e_so_um_romano_sobrevive():
    """O erro que este teste trava: em romance classico o titulo do capitulo E
    um numero sozinho ("I", "II", "XIV"), e livro moderno faz o mesmo com "4".

    `e_numero_de_pagina("I")` e `True` de proposito — a linha realmente TEM a
    cara de um numero de pagina. Quem separa os dois casos e a posicao: numero
    de pagina mora na borda, titulo mora no corpo. Sem essa guarda, o cleaner
    apagaria o indice do livro inteiro e ninguem notaria ate ouvir.
    """
    linhas: list[Linha] = []
    for pagina in range(6):
        linhas.append(linha(str(100 + pagina), pagina=pagina, y=0))  # numero, no topo
        if pagina == 0:
            # O titulo aparece UMA vez, no corpo, em fonte maior.
            linhas.append(linha("IV", pagina=pagina, y=40, tamanho=16.0))
        for i in range(8):
            linhas.append(
                linha(f"{PALAVRAS[(pagina * 8 + i) % len(PALAVRAS)]} seguindo adiante",
                      pagina=pagina, y=60 + i * 12)
            )
        linhas.append(linha("fim do trecho.", pagina=pagina, y=180, x1=150.0))

    blocos = cleaner.limpar(linhas, largura_pagina=LARGURA)
    assert any(b.text == "IV" and b.kind == "heading" for b in blocos)
    assert not any(b.text == "100" for b in blocos)


# --------------------------------------------------------------------------- #
#  Cabecalho / rodape recorrente
# --------------------------------------------------------------------------- #
def test_cabecalho_com_numero_variavel_e_uma_assinatura_so():
    """"Doze Horas de Terror 47" e "... 48" sao o MESMO cabecalho.

    Sem normalizar digito, cada pagina teria uma variante unica, a contagem
    daria 1 em todas e a heuristica nao pegaria nada.
    """
    linhas = []
    for pagina in range(8):
        linhas.append(linha(f"Doze Horas de Terror {40 + pagina}", pagina=pagina, y=0))
        linhas.append(linha(f"corpo do texto da pagina {pagina}", pagina=pagina, y=20))
    recorrentes = cleaner.achar_recorrentes(linhas)
    assert cleaner._assinatura("Doze Horas de Terror 47") in recorrentes


def test_frase_repetida_no_MIOLO_nao_e_cabecalho():
    """Refrao e epigrafe se repetem e NAO devem sumir. So a borda e candidata."""
    linhas = []
    for pagina in range(8):
        linhas.append(linha(f"primeira linha unica {pagina}", pagina=pagina, y=0))
        for i in range(10):
            linhas.append(linha(f"corpo {pagina} linha {i}", pagina=pagina, y=20 + i * 12))
        linhas.append(linha("e assim caminha a humanidade", pagina=pagina, y=160))
        for i in range(10):
            linhas.append(linha(f"mais corpo {pagina} linha {i}", pagina=pagina, y=180 + i * 12))
        linhas.append(linha(f"ultima linha unica {pagina}", pagina=pagina, y=320))
    recorrentes = cleaner.achar_recorrentes(linhas)
    assert cleaner._assinatura("e assim caminha a humanidade") not in recorrentes


def test_pagina_pobre_de_linhas_encolhe_a_zona_de_borda():
    """Numa pagina de 4 linhas, "as 2 primeiras e as 2 ultimas" e a pagina toda.

    Ai o corpo passaria a ser julgado pelas regras do cabecalho — e como a
    assinatura troca digito por `#`, "corpo da pagina 3" e "corpo da pagina 4"
    viram a mesma coisa e o texto do livro seria descartado como se fosse
    cabecalho. A zona encolhe justamente pra isso nao acontecer.
    """
    linhas = []
    for pagina in range(6):
        linhas.append(linha("Titulo Corrente", pagina=pagina, y=0))
        linhas.append(linha(f"corpo da pagina {pagina}", pagina=pagina, y=20))
        linhas.append(linha(f"mais corpo da pagina {pagina}", pagina=pagina, y=40))
        linhas.append(linha(str(40 + pagina), pagina=pagina, y=60))

    recorrentes = cleaner.achar_recorrentes(linhas)
    assert cleaner._assinatura("Titulo Corrente") in recorrentes
    assert cleaner._assinatura("corpo da pagina 3") not in recorrentes


def test_livro_curto_demais_nao_tem_estatistica_de_recorrencia():
    """Com 3 paginas, uma linha que aparece uma vez ja da 33%. Melhor nao opinar."""
    linhas = [linha("Titulo", pagina=p) for p in range(3)]
    assert cleaner.achar_recorrentes(linhas) == set()


# --------------------------------------------------------------------------- #
#  De-hifenizacao
# --------------------------------------------------------------------------- #
def test_hifen_de_quebra_junta_a_palavra():
    assert cleaner.juntar_hifen("aquele co-", "racao batia") == "aquele coracao batia"


def test_composto_proprio_nao_e_juntado():
    """"Rio-" + "Niteroi" e a ponte, nao quebra silabica. O sinal e a maiuscula.

    Falso negativo custa uma palavra mal pronunciada uma vez; falso positivo
    estraga "guarda-chuva" para sempre. As guardas inclinam pro lado barato.
    """
    assert cleaner.juntar_hifen("a ponte Rio-", "Niteroi caiu") is None


def test_linha_sem_hifen_nao_junta():
    assert cleaner.juntar_hifen("uma linha normal", "outra linha") is None


def test_hifen_depois_de_uma_letra_so_nao_junta():
    """Hifen solto depois de uma letra e quase sempre travessao mal extraido."""
    assert cleaner.juntar_hifen("a-", "gua") is None


# --------------------------------------------------------------------------- #
#  Refluxo de paragrafo
# --------------------------------------------------------------------------- #
def test_linhas_de_largura_cheia_viram_um_paragrafo_so():
    """O defeito que mais estraga a narracao: cada linha virar uma frase.

    Estas tres linhas sao um paragrafo. Se sairem como tres blocos, o player
    poe `pausa_entre_paragrafos_ms` duas vezes no meio de uma frase.
    """
    linhas = corpo(
        [
            "Era uma noite de novembro e a chuva batia sem parar nas",
            "vidracas do velho casarao onde ninguem morava havia mais",
            "de vinte anos, segundo diziam os vizinhos.",
        ]
    )
    # A ultima e curta e fecha com ponto: e o fim do paragrafo.
    linhas[-1] = linha(linhas[-1].texto, y=linhas[-1].y0, x1=200.0)
    blocos = cleaner.limpar(linhas, largura_pagina=LARGURA)
    assert len(blocos) == 1
    assert blocos[0].text.startswith("Era uma noite")
    assert blocos[0].text.endswith("os vizinhos.")


def test_linha_curta_terminada_em_ponto_fecha_paragrafo():
    linhas = [
        linha("Primeira linha cheia do paragrafo que continua adiante", y=0),
        linha("e termina aqui.", y=12, x1=150.0),
        linha("Comeca outro paragrafo, tambem de largura cheia agora", y=24),
        linha("e ele acaba assim.", y=36, x1=160.0),
    ]
    blocos = cleaner.limpar(linhas, largura_pagina=LARGURA)
    assert len(blocos) == 2


def test_travessao_abre_paragrafo_novo():
    """Sem isto um dialogo inteiro vira um bloco so e o TTS le as falas de dois
    personagens sem respirar entre elas."""
    linhas = [
        linha("— Voce viu aquilo? perguntou ele, ainda ofegante", y=0),
        linha("— Vi, respondeu ela sem tirar os olhos da janela", y=12),
    ]
    blocos = cleaner.limpar(linhas, largura_pagina=LARGURA)
    assert len(blocos) == 2


def test_ponto_no_meio_de_linha_cheia_nao_quebra_paragrafo():
    """"Termina em ponto" SOZINHO dispara em toda frase de prosa. Se fosse
    suficiente, todo paragrafo viraria uma frase por bloco."""
    linhas = corpo(
        [
            "Ele chegou tarde. A casa estava as escuras e nao havia sinal",
            "de ninguem em lugar nenhum daquele corredor comprido.",
        ]
    )
    linhas[-1] = linha(linhas[-1].texto, y=linhas[-1].y0, x1=200.0)
    blocos = cleaner.limpar(linhas, largura_pagina=LARGURA)
    assert len(blocos) == 1


# --------------------------------------------------------------------------- #
#  Fragmentos da mesma linha visual
# --------------------------------------------------------------------------- #
def test_texto_justificado_chega_fragmentado_e_e_remontado():
    """O defeito que so o acervo real mostrou, com a geometria medida.

    Em texto JUSTIFICADO com espaco largo, o PyMuPDF devolve **uma "linha" por
    palavra**. Estes numeros sao os de uma pagina de verdade dos Capelinos:

        y[472.1..486.3] x[ 28.3.. 94.1]  'magnificas '
        y[472.1..486.3] x[111.0..161.5]  'ocasioes '

    Sem remontar, cada palavra vira uma linha curta E recuada — dispara todas
    as regras de fim de paragrafo ao mesmo tempo. No livro inteiro dava 336
    blocos de uma palavra e 351 "frases" com menos de 12 caracteres.
    """
    pedacos = [
        Linha(texto="magnificas ", pagina=0, x0=28.3, y0=472.1, x1=94.1, y1=486.3, tamanho=13.9),
        Linha(texto="ocasioes ", pagina=0, x0=111.0, y0=472.1, x1=161.5, y1=486.3, tamanho=13.9),
        Linha(texto="do ", pagina=0, x0=178.4, y0=472.1, x1=196.3, y1=486.3, tamanho=13.9),
        Linha(texto="renascimento. ", pagina=0, x0=213.2, y0=472.1, x1=298.4, y1=486.3,
              tamanho=13.9),
    ]
    juntas = cleaner.juntar_fragmentos(pedacos, 420.0)
    assert len(juntas) == 1
    assert juntas[0].texto == "magnificas ocasioes do renascimento. "
    assert juntas[0].x0 == 28.3
    assert juntas[0].x1 == 298.4


def test_fragmento_da_outra_coluna_nao_e_costurado():
    """Duas colunas tambem tem pedacos na mesma faixa de Y. O que separa os dois
    casos e a LACUNA: vao entre palavras da ~4% da largura, vao entre colunas
    passa de GAP_COLUNA (8%) — o mesmo numero que o detector de coluna usa."""
    largura = 400.0
    pedacos = [
        Linha(texto="fim da esquerda", pagina=0, x0=20.0, y0=100.0, x1=180.0, y1=112.0),
        Linha(texto="comeco da direita", pagina=0, x0=220.0, y0=100.0, x1=380.0, y1=112.0),
    ]
    juntas = cleaner.juntar_fragmentos(pedacos, largura)
    assert len(juntas) == 2


def test_capitular_gruda_na_palavra():
    """"A" + "INDA" e "AINDA", nao "A INDA" — que o TTS leria como duas
    palavras. A assinatura e a fonte bem maior numa letra so."""
    pedacos = [
        Linha(texto="A", pagina=0, x0=50.0, y0=100.0, x1=80.0, y1=140.0, tamanho=36.0),
        Linha(texto="INDA ontem passei", pagina=0, x0=84.0, y0=100.0, x1=300.0, y1=112.0,
              tamanho=12.0),
    ]
    juntas = cleaner.juntar_fragmentos(pedacos, 400.0)
    assert juntas[0].texto == "AINDA ontem passei"


def test_palavra_de_uma_letra_em_fonte_normal_nao_gruda():
    """"a" + "casa" continua "a casa". O que autoriza grudar e a fonte maior."""
    pedacos = [
        Linha(texto="a", pagina=0, x0=50.0, y0=100.0, x1=58.0, y1=112.0, tamanho=12.0),
        Linha(texto="casa era grande", pagina=0, x0=64.0, y0=100.0, x1=200.0, y1=112.0,
              tamanho=12.0),
    ]
    juntas = cleaner.juntar_fragmentos(pedacos, 400.0)
    assert juntas[0].texto == "a casa era grande"


def pagina_com_capitular() -> list[Linha]:
    """A abertura de capitulo dos Capelinos, com a geometria real.

    Um "Y" de 3 linhas de altura na margem, e o paragrafo escorrendo recuado ao
    lado dele. Da quarta linha em diante o texto volta pra margem.
    """
    return [
        Linha(texto="Y", pagina=0, x0=28.0, y0=100.0, x1=68.0, y1=142.0, tamanho=36.0),
        Linha(texto="acob ben Matan, fariseu e rigoroso seguidor da lei",
              pagina=0, x0=72.0, y0=100.0, x1=407.0, y1=112.0, tamanho=13.9),
        Linha(texto="judaica, abastado membro do Sanhedrin, vivia",
              pagina=0, x0=72.0, y0=114.0, x1=407.0, y1=126.0, tamanho=13.9),
        Linha(texto="confortavelmente em Beit Lechem. Era um homem",
              pagina=0, x0=72.0, y0=128.0, x1=407.0, y1=140.0, tamanho=13.9),
        Linha(texto="grande, forte, de rosto duro e de palavras pouco",
              pagina=0, x0=28.0, y0=142.0, x1=407.0, y1=154.0, tamanho=13.9),
        Linha(texto="amenas.", pagina=0, x0=28.0, y0=156.0, x1=90.0, y1=168.0, tamanho=13.9),
    ]


def test_capitular_alta_nao_embaralha_o_paragrafo():
    """O pior defeito do M3, com a geometria medida no acervo.

    O "Y" ocupa 3 linhas de altura, logo sobrepoe 100% de cada uma das tres
    linhas ao lado. Medindo a sobreposicao contra a MENOR altura, as tres
    entravam na mesma banda e eram costuradas em ordem de `x` — o capitulo
    abria com "Ygrande, forte, ... em se" seguido de "acob ben Matan".
    """
    blocos = cleaner.limpar(pagina_com_capitular(), largura_pagina=LARGURA)
    junto = " ".join(b.text for b in blocos)
    assert junto.startswith("Yacob ben Matan, fariseu e rigoroso seguidor da lei judaica")
    assert "Ygrande" not in junto


def pagina_com_capitular_que_desce() -> list[Linha]:
    """A OUTRA geometria de capitular do acervo — `1-A Queda dos Anjos`, p.1.

    Numeros medidos no PDF, so transpostos pra perto de zero. A diferenca pro
    "Y" de Yacob esta em UM numero: a caixa do "O" comeca em `y0=567,41`, que
    cai **dentro** da linha que ele decora (`551,33..567,64`) em vez de junto
    com ela. Olhando so pra frente, o "O" gruda na linha de baixo.
    """
    return [
        Linha(texto="s sumerios eram uma raca proto-indo-europeia que se tinha",
              pagina=0, x0=99.68, y0=551.33, x1=578.10, y1=567.64, tamanho=16.0),
        Linha(texto="O", pagina=0, x0=42.54, y0=567.41, x1=118.49, y1=644.25, tamanho=75.5),
        Linha(texto="implantado no vale mesopotamico por volta do ano 8.500 a.C., tendo",
              pagina=0, x0=99.68, y0=572.41, x1=578.06, y1=588.72, tamanho=16.0),
        Linha(texto="vindo das margens do mar Caspio, atravessado o planalto do Ira e",
              pagina=0, x0=99.68, y0=593.47, x1=577.88, y1=609.78, tamanho=16.0),
        Linha(texto="alcancado o vale que os dois rios irmaos, Tigre e Eufrates, ladeavam.",
              pagina=0, x0=99.68, y0=614.53, x1=577.96, y1=630.84, tamanho=16.0),
    ]


def test_capitular_que_comeca_no_FIM_da_linha_gruda_pra_tras():
    """Ele leu isto na tela e ouviu no audio: "s sumerios ... tinha Oimplantado".

    Duas letras erradas num paragrafo de abertura nao parecem grande coisa ate
    lembrar que o TTS fala o que esta escrito: o Prologo abria dizendo "s
    sumerios" e emendava "Oimplantado" no meio da frase.
    """
    blocos = cleaner.limpar(pagina_com_capitular_que_desce(), largura_pagina=LARGURA)
    junto = " ".join(b.text for b in blocos)
    assert junto.startswith("Os sumerios eram uma raca")
    assert "Oimplantado" not in junto
    assert "tinha implantado no vale" in junto


def test_a_capitular_do_Yacob_continua_grudando_pra_FRENTE():
    """O contrapeso: as duas geometrias existem no mesmo acervo.

    Se a regra nova roubasse a capitular sempre pra linha anterior, o "Y" de
    Yacob passaria a decorar o titulo "Capitulo 1" acima dele — trocaria um
    defeito por outro, no mesmo livro.
    """
    linhas = [
        Linha(texto="Capitulo 1", pagina=0, x0=181.5, y0=60.0, x1=240.0, y1=76.0, tamanho=13.9),
        *pagina_com_capitular(),
    ]
    junto = " ".join(b.text for b in cleaner.limpar(linhas, largura_pagina=LARGURA))
    assert "Yacob ben Matan" in junto
    assert "Capitulo 1Y" not in junto and "YCapitulo" not in junto


def test_recuo_da_capitular_nao_pica_o_paragrafo():
    """As 3 linhas ao lado da capitular ficam TODAS recuadas. Se "a proxima
    esta recuada" bastasse pra abrir paragrafo, a abertura de cada capitulo
    sairia picada em quatro pedacos."""
    blocos = cleaner.limpar(pagina_com_capitular(), largura_pagina=LARGURA)
    assert len(blocos) == 1


def test_volta_para_a_margem_nao_abre_paragrafo():
    """E a TRANSICAO margem -> recuo que marca paragrafo novo. A linha que volta
    pra margem depois do recuo e continuacao, nao comeco."""
    linhas = [
        linha("Linha na margem que abre o texto e segue adiante", y=0, x0=28.0),
        linha("Primeira linha recuada, que abre um paragrafo novo", y=12, x0=60.0),
        linha("segunda linha dele, ja de volta na margem esquerda", y=24, x0=28.0),
        linha("e o fecho.", y=36, x0=28.0, x1=120.0),
    ]
    blocos = cleaner.limpar(linhas, largura_pagina=LARGURA)
    assert len(blocos) == 2
    assert blocos[1].text.startswith("Primeira linha recuada")
    assert blocos[1].text.endswith("e o fecho.")


def test_capitular_nao_faz_a_linha_virar_titulo():
    """O tamanho da linha remontada vem do pedaco mais LONGO. Se viesse da
    media, uma capitular de 36pt faria o paragrafo inteiro virar `heading`."""
    pedacos = [
        Linha(texto="A", pagina=0, x0=50.0, y0=100.0, x1=80.0, y1=140.0, tamanho=36.0),
        Linha(texto="INDA ontem passei por la naquela manha", pagina=0, x0=84.0, y0=100.0,
              x1=300.0, y1=112.0, tamanho=12.0),
    ]
    assert cleaner.juntar_fragmentos(pedacos, 400.0)[0].tamanho == 12.0


# --------------------------------------------------------------------------- #
#  Colunas
# --------------------------------------------------------------------------- #
def test_duas_colunas_saem_em_ordem_de_leitura():
    """Na ordem crua o texto alterna entre as colunas a cada linha: some no meio
    da frase e volta noutro assunto."""
    esquerda = [linha(f"esquerda {i}", y=i * 12, x0=20.0, x1=180.0) for i in range(5)]
    direita = [linha(f"direita {i}", y=i * 12, x0=220.0, x1=380.0) for i in range(5)]
    # Intercalado, que e como o extrator as vezes entrega.
    misturado = [ln for par in zip(esquerda, direita, strict=True) for ln in par]

    ordenado = cleaner.ordenar_colunas(misturado, LARGURA)
    textos = [ln.texto for ln in ordenado]
    assert textos[:5] == [f"esquerda {i}" for i in range(5)]
    assert textos[5:] == [f"direita {i}" for i in range(5)]


def test_pagina_de_coluna_unica_fica_como_esta():
    linhas = corpo([f"linha {i}" for i in range(10)])
    assert cleaner.ordenar_colunas(linhas, LARGURA) == linhas


def test_linha_de_largura_cheia_mata_a_hipotese_de_coluna():
    """Um titulo atravessando a pagina prova que ali nao ha duas colunas."""
    linhas = [linha(f"esquerda {i}", y=i * 12, x0=20.0, x1=180.0) for i in range(5)]
    linhas += [linha(f"direita {i}", y=i * 12, x0=220.0, x1=380.0) for i in range(5)]
    linhas.append(linha("TITULO QUE ATRAVESSA A PAGINA INTEIRA", y=200, x0=20.0, x1=380.0))
    assert cleaner._achar_corte_de_coluna(linhas, LARGURA) is None


# --------------------------------------------------------------------------- #
#  Classificacao de bloco
# --------------------------------------------------------------------------- #
def test_fonte_grande_e_titulo():
    assert cleaner.classificar_bloco("A Casa Vazia", tamanho=18.0, tamanho_corpo=10.0) == "heading"


def test_convencao_textual_e_titulo_mesmo_sem_fonte():
    """Muito PDF de acervo perde a informacao de fonte no OCR; so resta a regex."""
    assert cleaner.classificar_bloco("Capitulo IV", tamanho=0.0, tamanho_corpo=0.0) == "heading"


def test_formula_vira_caption_e_nao_e_apagada():
    formula = "x = (-b +/- sqrt(b^2 - 4ac)) / 2a"
    assert cleaner.classificar_bloco(formula, tamanho=10.0, tamanho_corpo=10.0) == "caption"


def test_paragrafo_normal_e_para():
    texto = "Era uma noite de novembro e a chuva batia sem parar nas vidracas."
    assert cleaner.classificar_bloco(texto, tamanho=10.0, tamanho_corpo=10.0) == "para"


def test_caption_continua_no_documento():
    """Marcar e nao apagar: `pular_legendas` decide na hora de narrar, e o erro
    da heuristica fica VISIVEL em vez de virar texto que sumiu."""
    linhas = [
        linha("Um paragrafo comum de prosa que segue adiante sem problema.", y=0, x1=200.0),
        linha("Fig. 3", y=20, x1=100.0),
    ]
    blocos = cleaner.limpar(linhas, largura_pagina=LARGURA)
    assert [b.kind for b in blocos] == ["para", "caption"]
    assert blocos[1].text == "Fig. 3"


# --------------------------------------------------------------------------- #
#  Pipeline completo
# --------------------------------------------------------------------------- #
def test_pipeline_tira_cabecalho_e_numero_de_pagina_e_conta_no_diagnostico():
    """O caso que o M3 existe pra resolver: "pagina 47" no meio da frase."""
    linhas: list[Linha] = []
    for pagina in range(6):
        linhas.append(linha("Doze Horas de Terror", pagina=pagina, y=0))
        for i in range(8):
            linhas.append(
                linha(
                    PALAVRAS[(pagina * 8 + i) % len(PALAVRAS)] + " e o texto segue",
                    pagina=pagina,
                    y=20 + i * 12,
                )
            )
        # Fecho diferente por pagina: um fecho IDENTICO em toda pagina cairia na
        # borda e seria descartado como rodape — corretamente, alias.
        linhas.append(
            linha(f"e {PALAVRAS[pagina]} de novo.", pagina=pagina, y=140, x1=180.0)
        )
        linhas.append(linha(str(40 + pagina), pagina=pagina, y=170))

    diag: dict[str, int] = {}
    blocos = cleaner.limpar(linhas, largura_pagina=LARGURA, diagnostico=diag)

    junto = " ".join(b.text for b in blocos)
    assert "Doze Horas de Terror" not in junto
    assert not any(cleaner.e_numero_de_pagina(b.text) for b in blocos)
    assert diag["numeros_de_pagina"] == 6
    assert diag["cabecalhos_rodapes"] == 6


def test_documento_vazio_nao_explode():
    assert cleaner.limpar([], largura_pagina=LARGURA) == []
    assert cleaner.limpar([linha("   ")], largura_pagina=LARGURA) == []


# --------------------------------------------------------------------------- #
#  Tipografia espacada (capa) — 2026-09-25
# --------------------------------------------------------------------------- #
def test_capa_com_letras_espacadas_nao_e_prosa():
    """Ele ouviu a capa ser lida letra por letra.

    O texto cru do PDF e `'A S A G A D O S C A P E L I N O S '`: espaco simples
    entre tudo, entao as palavras nao existem mais na string e nao ha como
    remontar. O que da pra fazer e nao narrar — fica na tela, calado.
    """
    capa = "A S A G A D O S C A P E L I N O S VOLUME l A QUEDA DOS ANJOS"
    assert cleaner.classificar_bloco(capa, 18.0, 16.0) == "caption"
    assert cleaner.classificar_bloco("H E R E S I S", 16.0, 16.0) == "caption"


@pytest.mark.parametrize(
    "texto",
    [
        # Dialogo curto: e o que mais se aproxima do limiar na prosa real dele
        # (2 letras soltas em 4 palavras = 0,50), e tem que continuar sendo fala.
        "- E o outro?",
        "- E a princesa Teye.",
        "O senhor e meu pai? O senhor e o rei?",
        "O rei comecava a perder a paciencia:",
        # Pior caso construido: 9 letras soltas em 14 palavras (fracao 0,64).
        # A primeira versao da regra contava fracao e calava isto.
        "a casa e o campo e o rio e o mar e a serra",
        # Prosa REAL do acervo com uma palavra espacada no meio ("c o m"):
        # corrida 4. Calar o paragrafo inteiro por causa dela seria pior do que
        # ler a palavra errada — por isso o corte e 6, e nao 3.
        "a sacerdotisa, ja incomodada c o m a espera, olhou para tras",
    ],
)
def test_prosa_com_muitas_palavras_de_uma_letra_continua_prosa(texto):
    """O contrapeso medido: em portugues "a", "e" e "o" sao palavras.

    Um limiar apertado demais calaria dialogo. Estes casos saem do acervo real
    (Capelinos vol. 1 e 3), e o ultimo e um pior-caso construido de proposito.
    """
    assert cleaner.classificar_bloco(texto, 12.0, 12.0) == "para"


# --------------------------------------------------------------------------- #
#  Entrelinha generosa: o PDF diagramado que virava telegrama
# --------------------------------------------------------------------------- #
#
# Relatado em 2026-09-25 com print: em `01 UNIVERSO TRIPOLAR Vol 01 - Garota
# Armadura`, CADA LINHA do PDF virava um paragrafo. O destaque da UI andava
# linha a linha, cada uma ganhava os 400 ms de pausa de paragrafo, e a palavra
# quebrada no fim da linha nunca se juntava ("ardua-" + "mente"), porque a
# de-hifenizacao so acontece dentro de um grupo.
#
# A geometria abaixo e a MEDIDA no PDF dele, nao inventada: altura de linha
# 13,31 pt, passo de 24 pt, folga uniforme de 10,7 pt, mesmo x0, largura cheia.
# O limiar antigo (0,55 x 13,31 = 7,32) cortava em todas.
ALTURA_REAL = 13.31
PASSO_REAL = 24.0  # folga de 10,69 pt entre as caixas das linhas


def _diagramado(textos, *, x0=385.4, largura=192.0, y0=100.0, pagina=0):
    """Linhas com a entrelinha generosa medida no PDF dele."""
    return [
        Linha(
            texto=t,
            pagina=pagina,
            x0=x0,
            y0=y0 + i * PASSO_REAL,
            x1=x0 + largura,
            y1=y0 + i * PASSO_REAL + ALTURA_REAL,
            tamanho=10.0,
        )
        for i, t in enumerate(textos)
    ]


def test_entrelinha_generosa_NAO_quebra_paragrafo_a_cada_linha():
    """O teste que falha contra o limiar fixo.

    Sao as linhas do print dele. Com `GAP_VERTICAL * altura` o resultado eram
    seis blocos de uma linha; o certo e um paragrafo so.
    """
    linhas = _diagramado(
        [
            "Esta e uma historia sobre Maria,",
            "uma muito esforcada estudante de",
            "origem humilde que tenta ardua-",
            "mente passar no injusto Vestilubar",
            "Federal. Com o apoio de sua amorosa",
            "mae ela vai seguindo paralelamente",
        ]
        # Mais linhas do que `MIN_AMOSTRAS_FOLGA` exige pra reconhecer a
        # entrelinha; com poucas linhas o fallback antigo vale, de proposito.
        + [f"linha de enchimento numero {i} do mesmo paragrafo" for i in range(30)]
    )
    blocos = cleaner.limpar(linhas, largura_pagina=LARGURA)
    assert len(blocos) == 1, [b.text[:40] for b in blocos]


def test_com_as_linhas_juntas_a_palavra_hifenizada_se_junta():
    """O sintoma que ele viu na tela, e a consequencia direta do agrupamento."""
    linhas = _diagramado(
        [
            "origem humilde que tenta ardua-",
            "mente passar no injusto Vestilubar",
        ]
        + [f"linha de enchimento numero {i} do mesmo paragrafo" for i in range(30)]
    )
    texto = cleaner.limpar(linhas, largura_pagina=LARGURA)[0].text
    assert "arduamente" in texto
    assert "ardua- mente" not in texto


def test_linha_em_BRANCO_ainda_abre_paragrafo_com_entrelinha_generosa():
    """O contrapeso, e o que impede a correcao de virar "nunca quebra".

    Calibrar pela entrelinha do documento nao pode cegar o sinal de verdade:
    pular uma linha continua sendo paragrafo novo, so que agora medido contra
    os 24 pt do documento em vez dos 13,31 pt da letra.
    """
    linhas = _diagramado(
        [f"linha de enchimento numero {i} do primeiro paragrafo" for i in range(30)]
    )
    ultimo = linhas[-1]
    # Um passo inteiro a mais: e o que uma linha vazia faz.
    segundo = _diagramado(
        ["Comeca aqui o segundo paragrafo, depois de uma linha vazia."],
        y0=ultimo.y1 + PASSO_REAL,
    )
    blocos = cleaner.limpar(linhas + segundo, largura_pagina=LARGURA)
    assert len(blocos) == 2, [b.text[:40] for b in blocos]


def test_entrelinha_apertada_continua_como_antes():
    """`A Queda dos Anjos` nao pode mudar: 1.077 blocos antes e depois.

    Entrelinha de 4,8 pt com letra de 16,31: o limiar novo (4,8 + 8,2 = 13,0)
    e o antigo (8,97) dao o mesmo resultado aqui. A correcao tinha que consertar
    um livro sem tocar no outro.
    """
    apertado = [
        Linha(
            texto=f"linha {i} de um paragrafo com entrelinha apertada de verdade",
            pagina=0,
            x0=50.0,
            y0=i * 21.1,
            x1=LARGURA,
            y1=i * 21.1 + 16.31,
            tamanho=10.0,
        )
        for i in range(30)
    ]
    assert len(cleaner.limpar(apertado, largura_pagina=LARGURA)) == 1


def test_sem_entrelinha_reconhecivel_cai_no_criterio_antigo():
    """Pagina solta (capa, indice) nao tem entrelinha: nao invente uma.

    `_folga_tipica` devolve `None` e o `GAP_VERTICAL` antigo volta a valer —
    palpitar uma entrelinha com quatro linhas seria pior que nao ter.
    """
    poucas = _diagramado(["Titulo da capa", "Subtitulo", "Autor"])
    assert cleaner._folga_tipica(poucas, ALTURA_REAL) is None
