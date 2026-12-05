"""Testes de `language`, `montagem`, `cache`, `txt_reader` e `registry`.

Nenhum abre PDF: o que precisava de PyMuPDF ficou no `pdf_reader`, que e fino de
proposito. O teste com livro de verdade e o `dump` da CLI (§11 do PLANO), e ele
depende da pasta dele — logo, `@pytest.mark.livros`, fora do default.
"""

from __future__ import annotations

import pytest

from aidiobook.ingest import cache, language, montagem, registry, txt_reader
from aidiobook.ingest.base import PARSER_VERSAO, Block, Document

PT = (
    "Era uma noite de novembro e a chuva batia sem parar nas vidracas do velho "
    "casarao onde ninguem morava havia mais de vinte anos, segundo diziam os "
    "vizinhos que passavam por ali todos os dias."
)
EN = (
    "It was a cold night in November and the rain kept beating against the "
    "windows of the old house where nobody had lived for more than twenty "
    "years, according to the neighbours who walked past every day."
)


# --------------------------------------------------------------------------- #
#  language
# --------------------------------------------------------------------------- #
def test_detecta_portugues():
    assert language.detectar(PT)[0] == "pt"


def test_detecta_ingles():
    assert language.detectar(EN)[0] == "en"


def test_prior_do_livro_manda_no_paragrafo_curto():
    """O problema real nao e detectar idioma: e NAO trocar de voz sem motivo.

    "Yes, of course." tem 16 chars. Sem esta guarda, uma citacao curta em ingles
    faz a narracao mudar de pessoa no meio do paragrafo e voltar na frase
    seguinte — situacao real nos Classicos e nos Capelinos.
    """
    assert language.idioma_do_paragrafo("Yes, of course.", "pt") == "pt"


def test_paragrafo_longo_em_ingles_contraria_o_prior():
    """Trocar exige evidencia forte, mas evidencia forte TEM que funcionar:
    senao um capitulo inteiro em ingles seria narrado com voz portuguesa."""
    assert language.idioma_do_paragrafo(EN, "pt") == "en"


@pytest.mark.parametrize(
    "texto",
    [
        "9.8 Torque . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . .",
        "A 1/4 A2 x + A2 y + A2 z 1/4 ( x2 - x1 )2 + y2 - y1 ( )2 + z2 - z1 ( )2",
        "C2 1/4 C C 1/4 B - A ( ) ( B - A ) 1/4 B B + A A - 2B A",
    ],
)
def test_formula_e_sumario_nao_trocam_o_idioma(texto):
    """Medido no Springer do acervo: 890 frases de um livro INGLES sairam
    marcadas como portugues, e todas eram formula ou pontilhado de sumario.

    Passam dos 40 caracteres com folga e nao tem lingua nenhuma dentro — o
    limiar de CARACTERE nao percebia a diferenca. Deteccao de idioma precisa
    de palavra. Com a porta de `MIN_PALAVRAS_OVERRIDE`, o vazamento caiu de
    890 para 129 frases (0,2%).
    """
    assert language.idioma_do_paragrafo(texto, "en") == "en"


def test_idioma_desconhecido_cai_no_padrao():
    assert language.normalizar("fr-FR") == language.PADRAO
    assert language.normalizar("pt-BR") == "pt"
    assert language.normalizar("PORTUGUESE") == "pt"


def test_heuristico_sozinho_acerta_o_par_pt_en():
    """O fallback existe pra que a suite nao dependa de um pacote de ~100 MB.
    PT vs EN e o caso facil da deteccao de idioma — o dificil e PT vs ES."""
    assert language._heuristico(PT)[0] == "pt"
    assert language._heuristico(EN)[0] == "en"


def test_texto_sem_sinal_nenhum_nao_tem_opiniao():
    idioma, confianca = language._heuristico("Rio 1975 XIV")
    assert idioma == language.PADRAO
    assert confianca == 0.0


# --------------------------------------------------------------------------- #
#  montagem
# --------------------------------------------------------------------------- #
def blocos(*textos: str) -> list[Block]:
    return [Block(idx=i, kind="para", text=t) for i, t in enumerate(textos)]


def test_ord_e_global_e_denso():
    """Invariante do `base.py`: `ord` nao reinicia por capitulo.

    Ele vira nome de shard no cache de audio e valor salvo no progresso. Se
    reiniciasse, a frase 12 do capitulo 3 colidiria com a 12 do capitulo 7 — e
    o usuario voltaria pro lugar errado do livro.
    """
    corpo = [
        Block(idx=0, kind="heading", text="Capitulo I"),
        Block(idx=1, kind="para", text="Primeira frase. Segunda frase."),
        Block(idx=2, kind="heading", text="Capitulo II"),
        Block(idx=3, kind="para", text="Terceira frase. Quarta frase."),
    ]
    doc = montagem.montar(corpo, book_id="x", titulo="t")
    ords = [s.ord for _c, _b, s in doc.sentencas()]
    assert ords == list(range(len(ords)))
    assert len(doc.chapters) == 2


def test_heading_vazio_nao_abre_capitulo_morto():
    """Um titulo de duas linhas ("CAPITULO IV" / "A Casa Vazia") viraria dois
    capitulos, um deles sem uma frase — e a lista da UI encheria de entrada
    morta."""
    corpo = [
        Block(idx=0, kind="heading", text="CAPITULO IV"),
        Block(idx=1, kind="heading", text="A Casa Vazia"),
        Block(idx=2, kind="para", text="O texto do capitulo comeca aqui."),
    ]
    doc = montagem.montar(corpo, book_id="x", titulo="t")
    assert len(doc.chapters) == 1
    # E os dois viram um titulo so, que e o que o leitor esperaria ver na lista.
    assert doc.chapters[0].title == "CAPITULO IV — A Casa Vazia"


def test_toc_manda_mais_que_heading():
    """O indice foi escrito por quem diagramou o livro; a heuristica so chuta."""
    corpo = [
        Block(idx=0, kind="para", text="Rosto e dedicatoria.", pagina=0),
        Block(idx=1, kind="para", text="Comeco do primeiro capitulo.", pagina=5),
        Block(idx=2, kind="para", text="Comeco do segundo capitulo.", pagina=20),
    ]
    doc = montagem.montar(
        corpo, book_id="x", titulo="t", toc=[("A Chegada", 5), ("A Partida", 20)]
    )
    assert [c.title for c in doc.chapters] == ["Inicio", "A Chegada", "A Partida"]


def test_texto_antes_do_primeiro_marco_do_toc_nao_e_jogado_fora():
    """Rosto, dedicatoria e epigrafe sao texto do livro, e ha quem ouca."""
    corpo = [Block(idx=0, kind="para", text="Para minha mae.", pagina=0)]
    corpo.append(Block(idx=1, kind="para", text="Capitulo de verdade.", pagina=3))
    doc = montagem.montar(corpo, book_id="x", titulo="t", toc=[("Um", 3)])
    assert doc.chapters[0].blocks[0].text == "Para minha mae."


def test_frase_leva_texto_e_fala_separados():
    doc = montagem.montar(blocos("Nasceu em 1975."), book_id="x", titulo="t")
    frase = doc.chapters[0].blocks[0].sentences[0]
    assert frase.text == "Nasceu em 1975."
    assert "mil novecentos" in frase.speech


# --------------------------------------------------------------------------- #
#  cache
# --------------------------------------------------------------------------- #
def documento() -> Document:
    return montagem.montar(
        blocos("Primeira frase do livro. Segunda frase dele.", "Outro paragrafo aqui."),
        book_id="abc123",
        titulo="Um Livro",
        autor="Alguem",
    )


def test_cache_ida_e_volta(tmp_path):
    doc = documento()
    assert cache.gravar(doc, raiz=tmp_path) is not None

    lido = cache.ler("abc123", raiz=tmp_path)
    assert lido is not None
    assert lido.title == doc.title
    assert lido.n_sentences == doc.n_sentences
    assert [s.speech for _c, _b, s in lido.sentencas()] == [
        s.speech for _c, _b, s in doc.sentencas()
    ]


def test_versao_de_parser_diferente_nao_e_lida(tmp_path):
    """E o que faz melhorar uma heuristica invalidar o cache SOZINHO. Sem isso
    existe o cenario pior de todos: a correcao parece nao ter funcionado porque
    o cache velho continua sendo servido."""
    doc = documento()
    doc.parser_version = PARSER_VERSAO + 1
    cache.gravar(doc, raiz=tmp_path)
    assert cache.ler("abc123", raiz=tmp_path) is None


def test_cache_corrompido_e_um_nao_evento(tmp_path):
    destino = cache.caminho_de("abc123", raiz=tmp_path)
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_bytes(b"isto nao e gzip")
    assert cache.ler("abc123", raiz=tmp_path) is None
    assert not destino.exists()  # apagado, pra reparsear na proxima


def test_limpar_antigos_poupa_a_versao_atual(tmp_path):
    """Para livro OCRado este cache e a UNICA copia do texto: refazer o OCR
    custa horas. Limpar so pode tocar em versao velha."""
    doc = documento()
    cache.gravar(doc, raiz=tmp_path)
    velho = doc
    velho.parser_version = PARSER_VERSAO + 1
    cache.gravar(velho, raiz=tmp_path)

    assert cache.limpar_antigos(raiz=tmp_path) == 1
    assert cache.caminho_de("abc123", PARSER_VERSAO, tmp_path).exists()


def test_documento_sem_book_id_nao_vai_pro_cache(tmp_path):
    doc = montagem.montar(blocos("Uma frase."), book_id="", titulo="t")
    assert cache.gravar(doc, raiz=tmp_path) is None


# --------------------------------------------------------------------------- #
#  txt_reader
# --------------------------------------------------------------------------- #
def test_txt_cp1252_nao_vira_caractere_de_substituicao(tmp_path):
    """`.txt` de acervo brasileiro quase nunca e UTF-8. Ler como UTF-8 com
    `errors="replace"` "funciona" e enche o livro de U+FFFD."""
    arquivo = tmp_path / "livro.txt"
    arquivo.write_bytes("A coração não obedeceu.".encode("cp1252"))
    texto, encoding = txt_reader.ler_texto(arquivo)
    assert encoding == "cp1252"
    assert "coração" in texto
    assert "�" not in texto


def test_txt_utf8_nao_e_lido_como_latin1(tmp_path):
    arquivo = tmp_path / "livro.txt"
    arquivo.write_text("A coração não obedeceu.", encoding="utf-8")
    texto, encoding = txt_reader.ler_texto(arquivo)
    assert encoding == "utf-8"
    assert "Ã§" not in texto


def test_linha_em_branco_separa_paragrafo():
    corpo = txt_reader.blocos_de_texto("Primeiro paragrafo\nem duas linhas.\n\nSegundo aqui.")
    assert len(corpo) == 2
    assert corpo[0].text == "Primeiro paragrafo em duas linhas."


def test_txt_lido_ponta_a_ponta(tmp_path):
    arquivo = tmp_path / "livro.txt"
    arquivo.write_text(f"{PT}\n\n{PT}", encoding="utf-8")
    doc = txt_reader.TxtReader().ler(arquivo, book_id="t1")
    assert doc.lang_prior == "pt"
    assert doc.n_sentences >= 2


# --------------------------------------------------------------------------- #
#  registry
# --------------------------------------------------------------------------- #
def test_registry_escolhe_o_leitor_pela_extensao(tmp_path):
    pdf = tmp_path / "a.pdf"
    txt = tmp_path / "a.txt"
    pdf.touch()
    txt.touch()
    assert type(registry.make_reader(pdf)).__name__ == "PdfReader"
    assert type(registry.make_reader(txt)).__name__ == "TxtReader"


def test_extensao_desconhecida_nao_levanta(tmp_path):
    arquivo = tmp_path / "a.cbr"
    arquivo.touch()
    assert registry.make_reader(arquivo) is None


def test_classe_scan_nao_impede_a_leitura(tmp_path):
    """Um erro de classificacao do M2 nao pode impedir a leitura de um arquivo
    que o usuario pediu explicitamente pra abrir."""
    txt = tmp_path / "a.txt"
    txt.touch()
    assert registry.make_reader(txt, classe="scan") is not None


def test_abrir_usa_o_cache_na_segunda_vez(tmp_path):
    arquivo = tmp_path / "livro.txt"
    arquivo.write_text(PT, encoding="utf-8")

    primeiro = registry.abrir(arquivo, book_id="k1", raiz_cache=tmp_path)
    assert primeiro is not None
    assert cache.caminho_de("k1", raiz=tmp_path).exists()

    # Some com o arquivo: se vier documento, veio do cache.
    arquivo.unlink()
    segundo = registry.abrir(arquivo, book_id="k1", raiz_cache=tmp_path)
    assert segundo is not None
    assert segundo.n_sentences == primeiro.n_sentences


def test_abrir_sem_book_id_nao_toca_no_cache(tmp_path):
    """E o que o `dump` faz: ver o parser de AGORA, nao o de ontem."""
    arquivo = tmp_path / "livro.txt"
    arquivo.write_text(PT, encoding="utf-8")
    assert registry.abrir(arquivo, raiz_cache=tmp_path) is not None
    assert not list(tmp_path.glob("*.json.gz"))


@pytest.mark.livros
def test_marcador_de_livros_existe():
    """Placeholder do marcador declarado no pyproject: o teste com livro real e
    o `dump` da CLI, que depende da pasta dele estar acessivel."""


# --------------------------------------------------------------------------- #
#  Pronuncia: `speech` e DERIVADO, e o cache nao pode congelar derivado
# --------------------------------------------------------------------------- #
#
# Relatado em 2026-09-25 com print: ele cadastrou `padrinho -> Uatizapi` em
# Ajustes, reabriu o livro e o app falou "padrinho". A tela promete "vale no
# proximo livro que voce abrir" e a promessa era falsa justamente pros livros
# que ele ja tinha aberto — ou seja, todos os que ele estava usando pra testar.
PRON = (("Segunda", "Uatizapi"),)


def test_pronuncia_NOVA_vale_em_livro_JA_CACHEADO(tmp_path):
    """O teste que falha contra o codigo antigo.

    Grava o cache SEM pronuncia (o livro que ele ja tinha aberto) e le COM
    pronuncia (ele acabou de cadastrar). O `speech` tem que sair trocado.
    """
    cache.gravar(documento(), raiz=tmp_path)

    lido = cache.ler("abc123", raiz=tmp_path, pronuncias=PRON)
    assert lido is not None
    falas = [s.speech for _c, _b, s in lido.sentencas()]
    assert any("Uatizapi" in f for f in falas), falas


def test_TIRAR_a_pronuncia_desfaz_a_troca(tmp_path):
    """A outra metade do uso: ele erra a grafia, ouve, e remove da lista.

    Por isso `refazer_fala` roda SEMPRE, inclusive com a lista vazia — se so
    rodasse quando ha pronuncias, remover uma nunca teria efeito.
    """
    doc = documento()
    cache.refazer_fala(doc, PRON)
    cache.gravar(doc, raiz=tmp_path)

    lido = cache.ler("abc123", raiz=tmp_path, pronuncias=())
    falas = [s.speech for _c, _b, s in lido.sentencas()]
    assert not any("Uatizapi" in f for f in falas), falas


def test_o_TEXTO_da_tela_nunca_muda_com_a_pronuncia(tmp_path):
    """O contrapeso, e a promessa escrita na propria tela de Ajustes:
    "Muda so o que e falado — o texto na tela continua o do livro"."""
    original = [s.text for _c, _b, s in documento().sentencas()]
    cache.gravar(documento(), raiz=tmp_path)

    lido = cache.ler("abc123", raiz=tmp_path, pronuncias=PRON)
    assert [s.text for _c, _b, s in lido.sentencas()] == original


def test_o_ord_nao_se_mexe_ao_refazer_a_fala(tmp_path):
    """`ord` e o endereco dentro do cache de audio (item 15 do CLAUDE.md).

    `refazer_fala` troca a lista de frases; se `replace` deixasse cair `ord`
    ou `char_start`, o destaque da UI e o audio passariam a apontar pra frases
    diferentes — em silencio, que e o pior jeito.
    """
    doc = documento()
    antes = [(s.ord, s.char_start, s.lang) for _c, _b, s in doc.sentencas()]
    cache.refazer_fala(doc, PRON)
    assert [(s.ord, s.char_start, s.lang) for _c, _b, s in doc.sentencas()] == antes
