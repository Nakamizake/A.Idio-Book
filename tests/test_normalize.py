"""Testes do `ingest/normalize.py` — `text` (o que se le) -> `speech` (o que se fala)."""

from __future__ import annotations

import pytest

from aidiobook.ingest import normalize


# --------------------------------------------------------------------------- #
#  Numeros por extenso
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("n", "esperado"),
    [
        (0, "zero"),
        (7, "sete"),
        (16, "dezesseis"),
        (21, "vinte e um"),
        (100, "cem"),
        (101, "cento e um"),
        (256, "duzentos e cinquenta e seis"),
        (1000, "mil"),
        (1020, "mil e vinte"),
        (1100, "mil e cem"),
        (1234, "mil duzentos e trinta e quatro"),
        (1975, "mil novecentos e setenta e cinco"),
        (2026, "dois mil e vinte e seis"),
        (1_000_000, "um milhao"),
    ],
)
def test_cardinal_em_portugues(n, esperado):
    assert normalize.por_extenso(n) == esperado


def test_ano_e_lido_como_cardinal_comum():
    """Em portugues ano nao tem forma propria (diferente do ingles, que faz
    "nineteen seventy-five"). E o cardinal, e por isso nao ha caso especial."""
    assert normalize.por_extenso(1968) == "mil novecentos e sessenta e oito"


def test_ordinal_ate_dez_tem_forma_propria():
    assert normalize.ordinal_por_extenso(3) == "terceiro"
    assert normalize.ordinal_por_extenso(3, feminino=True) == "terceira"


def test_ordinal_alto_cai_no_cardinal():
    """"Vigesimo primeiro" e raro em prosa e facil de errar. O cardinal soa
    pior mas nunca esta errado."""
    assert normalize.ordinal_por_extenso(21) == "vinte e um"


# --------------------------------------------------------------------------- #
#  Romanos
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(("s", "n"), [("I", 1), ("IV", 4), ("XIV", 14), ("MCMXC", 1990)])
def test_romano_valido(s, n):
    assert normalize.romano_para_int(s) == n


@pytest.mark.parametrize("s", ["IIII", "VX", "", "ABC", "IC"])
def test_romano_invalido_vira_none(s):
    """So a forma canonica passa. "IIII" virando 4 estragaria uma sigla que por
    acaso so tem letras romanas — e sigla e comum em livro tecnico."""
    assert normalize.romano_para_int(s) is None


def test_romano_so_e_trocado_dentro_de_titulo_de_capitulo():
    assert "catorze" in normalize.normalizar("Capitulo XIV", lang="pt")


def test_romano_solto_nao_e_trocado():
    """"I" e pronome em ingles e "C" e nota musical. Fora do contexto de titulo,
    mexer nisso estraga mais do que conserta."""
    fala = normalize.normalizar("A vitamina C e o item I da lista", lang="pt")
    assert " C " in fala
    assert "cem" not in fala


# --------------------------------------------------------------------------- #
#  Abreviacoes, URL, e-mail
# --------------------------------------------------------------------------- #
def test_abreviacao_de_tratamento():
    assert normalize.normalizar("O Dr. Mendes chegou", lang="pt").startswith("O doutor Mendes")


def test_multitoken_com_espaco_no_meio():
    assert "por exemplo" in normalize.normalizar("Leve algo, p. ex. um casaco", lang="pt")


def test_url_vira_so_o_dominio():
    """Ler URL inteira em voz alta ("agá-tê-tê-pê-dois-pontos-barra-barra") e
    insuportavel e nao informa nada."""
    fala = normalize.normalizar("Veja em https://www.exemplo.com.br/pagina/2", lang="pt")
    assert "exemplo.com.br" in fala
    assert "https" not in fala


def test_email_vira_dominio():
    fala = normalize.normalizar("Escreva para fulano@exemplo.com hoje", lang="pt")
    assert "fulano" not in fala
    assert "exemplo.com" in fala


# --------------------------------------------------------------------------- #
#  A fronteira PT / EN
# --------------------------------------------------------------------------- #
def test_ingles_nao_expande_numero():
    """O espeak-ng le numero em ingles muito bem — o ingles e a lingua nativa
    dele. Escrever meia implementacao inglesa aqui seria pior que delegar."""
    assert normalize.normalizar("He was born in 1975", lang="en") == "He was born in 1975"


def test_portugues_expande_numero():
    assert "mil novecentos" in normalize.normalizar("Nasceu em 1975", lang="pt")


def test_separador_de_milhar_nao_vira_dois_numeros():
    fala = normalize.normalizar("Foram 1.305 paginas", lang="pt")
    assert "mil trezentos e cinco" in fala


def test_porcentagem():
    assert "vinte por cento" in normalize.normalizar("Cerca de 20% do total", lang="pt")


# --------------------------------------------------------------------------- #
#  Dicionario de pronuncia
# --------------------------------------------------------------------------- #
def test_pronuncia_troca_palavra_inteira():
    pares = (("Watson", "Uotson"),)
    assert normalize.normalizar("Watson chegou", lang="pt", pronuncias=pares) == "Uotson chegou"


def test_pronuncia_nao_troca_substring():
    """Trocar substring transformaria "Capelinos" dentro de "Capelinosaurus"."""
    pares = (("Capelinos", "Capelinus"),)
    fala = normalize.normalizar("um Capelinosaurus enorme", lang="pt", pronuncias=pares)
    assert fala == "um Capelinosaurus enorme"


@pytest.mark.parametrize("troca", [r"\1zinho", r"\g<0>", "Uot\\son", r"\n"])
def test_pronuncia_com_barra_invertida_e_literal_e_nao_template(troca):
    """A troca do `re.sub` e template; o valor do YAML dele nao pode ser.

    Sem isto, um `\\1` no `pronuncias.yaml` levanta `re.error` la dentro do
    `normalizar()` e o livro inteiro para de abrir — justo o contrario da regra
    de que o YAML dele nunca derruba o app.
    """
    assert normalize.aplicar_pronuncias("Watson chegou", (("Watson", troca),)) == f"{troca} chegou"
    normalize.normalizar("Watson chegou", lang="pt", pronuncias=(("Watson", troca),))


def test_pronuncias_de_arquivo_inexistente_nao_quebram(tmp_path):
    """Erro de digitacao dele no YAML nao pode impedir o livro de ser lido."""
    assert normalize.carregar_pronuncias(str(tmp_path / "nao_existe.yaml")) == ()


def test_pronuncias_de_yaml_invalido_sao_ignoradas(tmp_path):
    ruim = tmp_path / "pronuncias.yaml"
    ruim.write_text("palavras: [isto nao e um mapa", encoding="utf-8")
    assert normalize.carregar_pronuncias(str(ruim)) == ()


def test_pronuncias_lidas_do_yaml(tmp_path):
    bom = tmp_path / "pronuncias.yaml"
    bom.write_text("palavras:\n  Watson: Uotson\n", encoding="utf-8")
    assert normalize.carregar_pronuncias(str(bom)) == (("Watson", "Uotson"),)


def test_o_MESMO_arquivo_reescrito_nao_fica_preso_no_cache(tmp_path):
    """Ler duas vezes o mesmo caminho com conteudos diferentes.

    E o que o app faz toda hora: a tela de Ajustes reescreve SEMPRE o mesmo
    `pronuncias.yaml`. Com o cache so pelo caminho, o processo vivo servia a
    primeira leitura pra sempre — ele apagava a palavra, o disco mudava, e o
    app continuava falando a pronuncia apagada ate reiniciar (2026-09-27).

    Os testes que ja existiam nao pegavam isso porque cada um usa um `tmp_path`
    novo: caminho diferente, cache frio, defeito invisivel.
    """
    arquivo = tmp_path / "pronuncias.yaml"
    arquivo.write_text("palavras:\n  Watson: Uotson\n", encoding="utf-8")
    assert normalize.carregar_pronuncias(str(arquivo)) == (("Watson", "Uotson"),)

    arquivo.write_text("palavras:\n  Sherlock: Cherloqui\n", encoding="utf-8")
    assert normalize.carregar_pronuncias(str(arquivo)) == (("Sherlock", "Cherloqui"),)


def test_apagar_tudo_do_arquivo_vale_na_hora(tmp_path):
    """Esvaziar a lista e metade do uso — e era o caso que ele reclamou."""
    arquivo = tmp_path / "pronuncias.yaml"
    arquivo.write_text("palavras:\n  padrinho: Uatizapi\n", encoding="utf-8")
    assert normalize.carregar_pronuncias(str(arquivo)) == (("padrinho", "Uatizapi"),)

    arquivo.write_text("palavras: {}\n", encoding="utf-8")
    assert normalize.carregar_pronuncias(str(arquivo)) == ()


# --------------------------------------------------------------------------- #
#  A regra de ouro
# --------------------------------------------------------------------------- #
def test_normalizar_nunca_devolve_vazio_de_texto_com_conteudo():
    for texto in ["Ola.", "1975", "— Sim.", "https://x.com"]:
        assert normalize.normalizar(texto, lang="pt").strip()
