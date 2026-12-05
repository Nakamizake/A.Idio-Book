"""O modulo de OCR (M8): o leitor, o agrupamento de linhas e o pos-processamento.

Nada aqui depende do binario do Tesseract, e isso e uma decisao e nao uma
limitacao: o motor entra por um `Protocol` (`ocr_reader.MotorDeOcr`), entao um
`MotorFalso` de trinta linhas exercita o leitor inteiro. A suite nao pode
depender de 80 MB de binario opcional — se dependesse, ela deixaria de rodar
exatamente na maquina onde o modulo nao esta instalado, que e o caso que mais
precisa de teste.

O que este arquivo NAO cobre, e que so a medicao na pagina real dele cobre: a
**taxa de erro** do reconhecimento. Isso e criterio do §11 e nao vira assercao
— nenhum teste diz se "Aldeia" saiu "Aldeía".
"""

from __future__ import annotations

import pytest

from aidiobook.ingest import ocr_pos, ocr_reader
from aidiobook.ingest.ocr_reader import Palavra

DPI = 300
# 300 dpi: 1 ponto = 4,1666 px. Uma linha de corpo comeca na margem de 72 pt
# (uma polegada), ou seja 300 px.
PX_POR_PONTO = DPI / 72.0


def palavra(texto, x, y, larg=200, alt=50, linha=0, conf=95.0):
    return Palavra(
        texto=texto, x0=x, y0=y, x1=x + larg, y1=y + alt, confianca=conf, linha=linha
    )


# --------------------------------------------------------------------------- #
#  Pixels -> pontos: a conversao sem a qual TODA heuristica decide errado
# --------------------------------------------------------------------------- #
def test_as_linhas_saem_em_PONTOS_e_nao_em_pixels():
    """O `cleaner` compara recuo e largura contra a largura da pagina, que vem
    do PyMuPDF em pontos. Sem converter, toda linha pareceria 4,17x mais larga
    que a pagina inteira — e nenhuma heuristica levantaria erro, todas apenas
    decidiriam errado, em silencio.
    """
    linhas = ocr_reader.montar_linhas(
        [palavra("Era", x=300, y=600, larg=125, alt=50)], pagina=0, dpi=DPI
    )

    (ln,) = linhas
    assert ln.x0 == pytest.approx(72.0)
    assert ln.x1 == pytest.approx(102.0)
    assert ln.tamanho == pytest.approx(12.0)


def test_palavras_da_MESMA_linha_viram_uma_linha_so_na_ordem_da_leitura():
    palavras = [
        palavra("mar.", x=900, y=600, linha=7),
        palavra("Era", x=300, y=600, linha=7),
        palavra("uma", x=600, y=600, linha=7),
    ]
    (ln,) = ocr_reader.montar_linhas(palavras, pagina=3, dpi=DPI)

    assert ln.texto == "Era uma mar."
    assert ln.pagina == 3
    # A caixa e a UNIAO: e `x1` que diz ao `cleaner` "esta linha e curta, logo
    # e fim de paragrafo". Herdar o `x1` da primeira palavra faria toda linha
    # parecer curta e todo paragrafo ter uma frase.
    assert ln.x1 == pytest.approx((900 + 200) / PX_POR_PONTO)


def test_as_linhas_saem_de_CIMA_pra_baixo():
    """O motor numera as linhas como quiser; a ordem de leitura e geometrica."""
    palavras = [
        palavra("segunda", x=300, y=700, linha=0),
        palavra("primeira", x=300, y=600, linha=1),
    ]
    assert [ln.texto for ln in ocr_reader.montar_linhas(palavras, pagina=0, dpi=DPI)] == [
        "primeira",
        "segunda",
    ]


def test_o_tamanho_da_linha_e_a_MEDIANA_e_nao_a_media():
    """Uma palavra com um risco colado esticaria a media e faria a linha virar
    titulo — e titulo falso quebra o livro em capitulos que nao existem.
    """
    palavras = [
        palavra("uma", x=300, y=600, alt=50, linha=0),
        palavra("linha", x=600, y=600, alt=50, linha=0),
        palavra("suja", x=900, y=560, alt=200, linha=0),  # o risco
    ]
    (ln,) = ocr_reader.montar_linhas(palavras, pagina=0, dpi=DPI)

    assert ln.tamanho == pytest.approx(12.0)  # a media daria ~24


# --------------------------------------------------------------------------- #
#  Confianca
# --------------------------------------------------------------------------- #
def test_palavra_DUVIDOSA_fica_no_texto_e_so_e_contada():
    """Buraco no meio da frase e pior de ouvir do que uma palavra errada.

    O ouvido corrige "Aldeía"; nao corrige "a ___ sagrada".
    """
    diag: dict[str, int] = {}
    palavras = [
        palavra("a", x=300, y=600, linha=0, conf=98),
        palavra("Aldeia", x=400, y=600, linha=0, conf=31),
    ]
    (ln,) = ocr_reader.montar_linhas(
        palavras, pagina=0, dpi=DPI, confianca_minima=60, diagnostico=diag
    )

    assert ln.texto == "a Aldeia"
    assert diag["palavras_duvidosas"] == 1


def test_sem_limiar_ninguem_e_contado_como_duvidoso():
    diag: dict[str, int] = {}
    ocr_reader.montar_linhas(
        [palavra("x", x=0, y=0, conf=1)], pagina=0, dpi=DPI, confianca_minima=0, diagnostico=diag
    )
    assert diag.get("palavras_duvidosas", 0) == 0


# --------------------------------------------------------------------------- #
#  Pos-processamento: o que ele tira, e sobretudo o que ele NAO tira
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("cru", "esperado"),
    [
        ("a casa | do rio", "a casa do rio"),  # risco da lombada
        ("ele   falou  assim", "ele falou assim"),
        ("¦ Era uma vez", "Era uma vez"),
        ("", ""),
    ],
)
def test_ruido_de_digitalizacao_sai(cru, esperado):
    assert ocr_pos.arrumar(cru) == esperado


@pytest.mark.parametrize(
    "texto",
    [
        "— E o outro? — perguntou",  # travessao de fala: constante em romance PT
        "Ele parou ... e voltou",
        "a carne do forno",  # o que a regra `rn`->`m` do PLANO estragaria
        "em 1975 ele partiu",  # o que a regra `1`->`l` estragaria
    ],
)
def test_o_que_o_pos_processamento_NAO_pode_tocar(texto):
    """As trocas de caractere do PLANO sao ambiguas em portugues.

    Elas so ficam seguras com um dicionario PT-BR decidindo "a palavra
    resultante existe e a original nao" — que e medicao que ainda nao foi
    feita. Este teste e o que impede alguem de ligar a regra sem o dicionario.
    """
    assert ocr_pos.arrumar(texto) == texto


# --------------------------------------------------------------------------- #
#  O leitor inteiro, com motor falso e PDF de verdade
# --------------------------------------------------------------------------- #
class MotorFalso:
    """Devolve sempre as mesmas duas linhas, e registra quantas vezes rodou."""

    def __init__(self) -> None:
        self.paginas = 0

    def reconhecer(self, png: bytes, *, idiomas: str) -> list[Palavra]:
        self.paginas += 1
        assert png[:4] == b"\x89PNG", "o motor recebeu algo que nao e uma imagem"
        return [
            palavra("Era", x=300, y=600, larg=120, linha=0),
            palavra("uma", x=430, y=600, larg=130, linha=0),
            palavra("vez.", x=570, y=600, larg=140, linha=0),
        ]


def pdf(tmp_path, texto: str = "", nome: str = "livro.pdf"):
    """Um PDF de uma pagina. Sem texto = a imagem pura de um scan."""
    fitz = pytest.importorskip("fitz")
    doc = fitz.open()
    pagina = doc.new_page()
    if texto:
        pagina.insert_text((72, 100), texto, fontsize=11)
    caminho = tmp_path / nome
    doc.save(caminho)
    doc.close()
    return caminho


def test_pagina_SEM_camada_de_texto_passa_pelo_OCR(tmp_path):
    motor = MotorFalso()
    doc = ocr_reader.OcrPdfReader(motor).ler(pdf(tmp_path), book_id="a" * 64)

    assert motor.paginas == 1
    assert doc.n_sentences == 1
    assert next(doc.sentencas())[2].text == "Era uma vez."
    assert doc.diagnostico["paginas_ocradas"] == 1


def test_pagina_que_JA_TEM_texto_nao_passa_pelo_OCR(tmp_path):
    """O Springer do acervo dele e um scan COM camada de OCR embutida (1.825
    chars/pagina, medido no M2). Re-OCRar isso troca um texto bom por um pior
    e gasta 1-3 s por pagina pra fazer o estrago.
    """
    texto = "Ninguem reparou no homem parado na esquina, e ele esperava alguem."
    motor = MotorFalso()
    doc = ocr_reader.OcrPdfReader(motor).ler(pdf(tmp_path, texto), book_id="a" * 64)

    assert motor.paginas == 0
    assert doc.diagnostico["paginas_com_texto"] == 1
    assert texto in next(doc.sentencas())[2].text


def test_uma_pagina_que_explode_nao_derruba_o_livro(tmp_path):
    """Livro escaneado de 300 paginas com uma pagina ruim continua sendo um
    livro de 299 paginas — nao um erro na tela de quem so queria ouvir.
    """

    class MotorQueQuebra(MotorFalso):
        def reconhecer(self, png, *, idiomas):
            raise RuntimeError("tesseract morreu")

    doc = ocr_reader.OcrPdfReader(MotorQueQuebra()).ler(pdf(tmp_path), book_id="a" * 64)
    assert doc.n_sentences == 0  # vazio, e sem excecao


def test_o_progresso_e_informado_pagina_a_pagina(tmp_path):
    """OCR leva minutos; barra de progresso e requisito do §OCR do PLANO."""
    visto = []
    ocr_reader.OcrPdfReader(MotorFalso()).ler(
        pdf(tmp_path), book_id="a" * 64, progresso=lambda i, n: visto.append((i, n))
    )
    assert visto == [(1, 1)]


# --------------------------------------------------------------------------- #
#  A capacidade opcional
# --------------------------------------------------------------------------- #
def test_sem_o_modulo_instalado_o_registry_nao_oferece_OCR(monkeypatch):
    """"Capacidade ausente vira funcionalidade ausente, nunca crash.\""""
    from aidiobook.ingest import registry

    monkeypatch.setattr(registry, "ocr_disponivel", lambda: False)
    leitor = registry.make_reader(__import__("pathlib").Path("x.pdf"), classe="scan")

    assert leitor is not None  # cai no PdfReader, que devolve documento vazio
    assert not isinstance(leitor, ocr_reader.OcrPdfReader)


def test_pasta_do_modulo_SEM_o_binario_nao_liga_a_capacidade(monkeypatch, caplog):
    """Instalacao pela metade e o caso real, e ela nao pode ser silenciosa.

    Sem esta checagem o livro `scan` iria pro leitor de OCR e voltaria vazio:
    o mesmo sintoma de "nao tem OCR instalado", so que com o modulo instalado
    e nenhuma linha no log explicando a diferenca.
    """
    from aidiobook.ingest import registry

    monkeypatch.setattr(registry, "ocr_disponivel", lambda: True)
    monkeypatch.setattr(ocr_reader, "disponivel", lambda: False)

    with caplog.at_level("WARNING"):
        leitor = registry.make_reader(__import__("pathlib").Path("x.pdf"), classe="scan")

    assert not isinstance(leitor, ocr_reader.OcrPdfReader)
    assert any("incompleto" in r.getMessage() for r in caplog.records)
