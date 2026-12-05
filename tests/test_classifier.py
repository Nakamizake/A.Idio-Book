"""Testes do classificador — a metade PURA, sem arquivo nenhum.

O ponto de `classificar()` ser funcao pura e exatamente este: as regras que
decidem se um livro aparece ou some da biblioteca dele sao verificaveis sem
PDF, sem disco e sem rede.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from aidiobook.library import metadata
from aidiobook.library.classifier import (
    CHARS_PROSA,
    CHARS_VAZIO,
    RAZAO_TECNICO,
    Amostra,
    classificar,
    contar_texto,
    paginas_da_amostra,
)

TRECHOS = Path(__file__).resolve().parent.parent / "scripts" / "trechos"


def amostra(**kw) -> Amostra:
    """Amostra de um romance comum; sobrescreva so o que o teste investiga."""
    base = dict(
        paginas_total=200,
        paginas_amostradas=5,
        chars=5 * 1800,
        chars_uteis=5 * 1500,
        chars_nao_alfa=5 * 90,  # 6% — pontuacao normal de prosa
        bytes_arquivo=3 * 1024 * 1024,
    )
    base.update(kw)
    return Amostra(**base)


# --------------------------------------------------------------------------- #
#  As quatro classes
# --------------------------------------------------------------------------- #
def test_romance_e_prosa():
    assert classificar(amostra()).classe == "prosa"


def test_muito_nao_alfabetico_e_tecnico():
    # Mesma densidade de texto, mas 40% de simbolo/numero: Springer.
    v = classificar(amostra(chars_nao_alfa=5 * 600))
    assert v.classe == "tecnico"
    assert "nao-alfabeticos" in v.motivo


def test_pagina_imagem_cinza_e_scan():
    v = classificar(
        amostra(chars=0, chars_uteis=0, chars_nao_alfa=0, cobertura_imagem_max=0.98, imagem_cinza=True)
    )
    assert v.classe == "scan"
    assert "OCR" in v.motivo


def test_pagina_imagem_colorida_e_pesada_e_artbook():
    v = classificar(
        amostra(
            chars=0,
            chars_uteis=0,
            chars_nao_alfa=0,
            paginas_total=120,
            bytes_arquivo=120 * 900 * 1024,  # 900 KB/pagina
            cobertura_imagem_max=0.99,
            imagem_cinza=False,
        )
    )
    assert v.classe == "imagem"


def test_sem_texto_e_sem_imagem_nao_inventa_classe():
    v = classificar(amostra(chars=0, chars_uteis=0, chars_nao_alfa=0))
    assert v.classe == "desconhecido"


def test_sem_pagina_lida_e_desconhecido():
    assert classificar(Amostra()).classe == "desconhecido"


# --------------------------------------------------------------------------- #
#  A regra que mais importa: na duvida, MOSTRAR
# --------------------------------------------------------------------------- #
def test_scan_pesado_em_cinza_nao_vira_imagem_escondida():
    """Scan de 300 dpi passa de 250 KB/pagina — nao pode ser escondido como artbook.

    Este e o erro caro: `imagem` some da biblioteca por padrao, e ele nao teria
    como descobrir que o livro existia.
    """
    v = classificar(
        amostra(
            chars=0,
            chars_uteis=0,
            chars_nao_alfa=0,
            paginas_total=300,
            bytes_arquivo=300 * 800 * 1024,
            cobertura_imagem_max=0.97,
            imagem_cinza=True,
        )
    )
    assert v.classe == "scan"


def test_texto_esparso_sem_imagem_continua_visivel():
    """Poesia / livro infantil / fonte grande: pouco texto nao e defeito."""
    poucos = int((CHARS_VAZIO + CHARS_PROSA) / 2)
    v = classificar(amostra(chars=5 * poucos, chars_uteis=5 * poucos, chars_nao_alfa=5 * 12))
    assert v.classe == "prosa"


def test_zona_ambigua_com_pagina_imagem_vai_pro_ocr():
    """Camada de texto fraca sobre pagina escaneada: melhor OCR do que meia leitura."""
    poucos = int((CHARS_VAZIO + CHARS_PROSA) / 2)
    v = classificar(
        amostra(
            chars=5 * poucos,
            chars_uteis=5 * poucos,
            chars_nao_alfa=5 * 12,
            cobertura_imagem_max=0.95,
            imagem_cinza=True,
        )
    )
    assert v.classe == "scan"


# --------------------------------------------------------------------------- #
#  Amostragem de paginas
# --------------------------------------------------------------------------- #
def test_amostra_nunca_comeca_na_capa():
    """A 1a pagina e capa (imagem pura) — inclui-la classificaria romance como scan."""
    assert 0 not in paginas_da_amostra(200)


def test_amostra_espalha_pelo_miolo():
    idx = paginas_da_amostra(1000)
    assert idx == [100, 300, 500, 700, 900]


def test_amostra_de_livro_curto_pega_tudo():
    assert paginas_da_amostra(3) == [0, 1, 2]


def test_amostra_de_livro_vazio():
    assert paginas_da_amostra(0) == []


def test_amostra_nunca_estoura_o_indice():
    for n in range(1, 60):
        assert all(0 <= i < n for i in paginas_da_amostra(n))


# --------------------------------------------------------------------------- #
#  Contagem de caracteres, contra os trechos reais do acervo dele
# --------------------------------------------------------------------------- #
def test_espaco_nao_conta_como_nao_alfabetico():
    chars, uteis, nao_alfa = contar_texto("a b c")
    assert (chars, uteis, nao_alfa) == (5, 3, 0)


@pytest.mark.parametrize("nome", ["pt-epico", "pt-coloquial"])
def test_prosa_real_fica_abaixo_do_limiar_tecnico(nome):
    """Os trechos do bake-off sao prosa PT-BR: tem que dar razao baixa."""
    texto = (TRECHOS / f"{nome}.txt").read_text(encoding="utf-8")
    _, uteis, nao_alfa = contar_texto(texto)
    assert nao_alfa / uteis < 0.12, f"{nome}: {nao_alfa / uteis:.1%} de nao-alfabeticos"


def test_prosa_de_livro_tecnico_tambem_e_prosa():
    """Prosa tecnica em ingles tem poucos nao-alfabeticos — tanto quanto um romance.

    Descoberta ao escrever este teste, e ela corrige uma leitura ingenua da
    regra: `tecnico` nao e "livro de assunto tecnico". Paragrafo de prosa
    continua sendo prosa mesmo num livro de engenharia — quem tem 25%+ de
    nao-alfabeticos e a PAGINA de formula, tabela e notacao. Por isso a
    amostragem pega 5 paginas espalhadas: e a mistura delas que decide.

    Consequencia pratica: um livro de engenharia so cai em `tecnico` se as paginas
    sorteadas forem densas de simbolo. Se cair em `prosa`, nao e falso
    positivo — e um livro que da mesmo pra ouvir.
    """
    tecnico = (TRECHOS / "en-tecnico.txt").read_text(encoding="utf-8")
    _, uteis, nao_alfa = contar_texto(tecnico)
    assert nao_alfa / uteis < RAZAO_TECNICO


def test_pagina_de_formula_dispara_o_tecnico():
    """O sinal existe — so nao esta em paragrafo de prosa. Aqui esta a pagina."""
    formula = "sigma = (F/A) * [1 + 2.5e-3 * (T - 298)]^0.5 ; n = 1,2,...,12 ; " * 20
    _, uteis, nao_alfa = contar_texto(formula)
    assert nao_alfa / uteis > RAZAO_TECNICO


# --------------------------------------------------------------------------- #
#  Figuras por pagina — o sinal que a razao de caracteres nao da
# --------------------------------------------------------------------------- #
def test_livro_denso_de_figura_e_tecnico():
    """Figura em toda pagina amostrada (5 em 5). Ai da pra afirmar."""
    v = classificar(amostra(imagens=5))
    assert v.classe == "tecnico"
    assert "figuras por pagina" in v.motivo


def test_romance_com_figura_ocasional_continua_prosa():
    v = classificar(amostra(imagens=1))  # 0,2 figuras/pagina
    assert v.classe == "prosa"


def test_duas_figuras_em_cinco_paginas_nao_basta_pra_tecnico():
    """O chao de ruido da amostragem — e o erro que o acervo real revelou.

    Com FIGURAS_TECNICO=0,3 este caso (0,4/pagina) virava `tecnico`, e ele era
    o PICO do histograma: 24 dos 134 tecnicos estavam exatamente aqui, mais 17
    em 0,6/0,8. Nao e propriedade do livro, e sorteio de pagina — a prova e que
    LinearAlgebra caia em `prosa` enquanto "The Joy of Science" caia em
    `tecnico`. Cinco romances Vaga-Lume levavam aviso de formula por isso.
    """
    assert classificar(amostra(imagens=2)).classe == "prosa"


def test_figura_por_pagina_nao_promete_separar_por_assunto():
    """Limite assumido: livro de matematica sem figura CAI em prosa, e tudo bem.

    `prosa` e o lado que mostra o livro sem aviso, entao errar pra ca custa
    pouco. Separar por ASSUNTO exigiria ler o conteudo — ou seja, um LLM.
    """
    algebra = classificar(amostra(imagens=0, chars_nao_alfa=5 * 90))
    assert algebra.classe == "prosa"


def test_fundo_de_scanner_nao_conta_como_figura():
    """A imagem que cobre a pagina inteira e o fundo do scan, nao uma figura.

    Nao e hipotese: o Springer do acervo dele E um scan com OCR — imagem
    bilevel cobrindo 1,09 da pagina em TODA pagina, mais 1.825 chars/pagina de
    camada de texto. Sem essa exclusao, todo livro escaneado com OCR decente
    levaria o aviso "muitas formulas/figuras" — errado, e justo em cima do
    tipo de livro que ele mais quer ouvir.
    """
    v = classificar(amostra(imagens=0, cobertura_imagem_max=1.09, imagem_cinza=True))
    assert v.classe == "prosa"


# --------------------------------------------------------------------------- #
#  Metadados
# --------------------------------------------------------------------------- #
def test_titulo_tira_numeracao_de_serie():
    assert metadata.titulo_de_arquivo(Path("1-A Queda dos Anjos.pdf")) == "A Queda dos Anjos"


def test_titulo_preserva_numero_que_e_o_titulo():
    assert metadata.titulo_de_arquivo(Path("1984.pdf")) == "1984"


def test_titulo_troca_underscore_por_espaco():
    assert metadata.titulo_de_arquivo(Path("Doze_Horas_de_Terror.pdf")) == "Doze Horas de Terror"


@pytest.mark.parametrize("lixo", ["Microsoft Word - doc1.doc", "untitled", "", "  ", "miolo.indd"])
def test_titulo_de_metadado_lixo_e_rejeitado(lixo):
    assert metadata.limpar_titulo(lixo) == ""


def test_titulo_de_metadado_bom_e_aceito():
    assert metadata.limpar_titulo("  A Queda dos  Anjos ") == "A Queda dos Anjos"


@pytest.mark.parametrize(
    "lixo",
    [
        "Security check | SpringerLink",
        "The_Big_NodeBook_v1.pdf_Free high-speed download | Baidu",
        "(Microsoft Word - Serie Vaga-lume - Corrida Infernal)",
    ],
)
def test_titulo_de_pagina_de_download_e_rejeitado(lixo):
    """Todos vistos no acervo real. O PDF herdou o <title> de quem o baixou."""
    assert metadata.limpar_titulo(lixo) == ""


def test_titulo_com_traco_nao_e_confundido_com_barra():
    assert metadata.limpar_titulo("Doze Horas de Terror - Marcos Rey")


def test_springer_vira_titulo_legivel():
    """60+ livros do acervo tem esse nome. Sem isso a coluna de titulo comeca
    toda com "2015 Book ..." — justo onde o olho procura o nome do livro."""
    assert metadata.titulo_de_arquivo(Path("2015_Book_LinearAlgebra.pdf")) == "Linear Algebra"


def test_springer_separa_sigla_de_palavra():
    nome = Path("2018_Book_AFirstIntroductionToQuantumPhy.pdf")
    assert metadata.titulo_de_arquivo(nome) == "A First Introduction To Quantum Phy"


def test_camelcase_so_vale_no_padrao_springer():
    """Quebrar CamelCase em nome qualquer estragaria titulo legitimo."""
    assert metadata.titulo_de_arquivo(Path("iPhone e McCarthy.pdf")) == "iPhone e McCarthy"


@pytest.mark.parametrize("lixo", ["Adobe Acrobat", "ABBYY FineReader", "Administrador", "usuario"])
def test_autor_de_ferramenta_e_rejeitado(lixo):
    assert metadata.limpar_autor(lixo) == ""


def test_autor_de_verdade_e_aceito():
    assert metadata.limpar_autor("Marcos Rey") == "Marcos Rey"
