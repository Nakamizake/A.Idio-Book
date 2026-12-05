"""Recuperacao de letras de PDF cuja fonte nao tem tabela de letras.

O defeito real (pasta "Classicos" dele, 2026-10-25) vinha de livros que nao
podem entrar no repositorio. Entao o PDF de teste e FABRICADO aqui com a mesma
doenca: uma fonte TrueType minima, montada byte a byte, embutida como o
Ghostscript 7.05 embute —

- codigos renumerados a partir de 1 (`/FirstChar 1`);
- sem `/ToUnicode` e sem `/Encoding`;
- o codigo 32 apontando pra um glifo que NAO e o espaco (o "z");
- uma linha "justificada", com as palavras posicionadas por `TJ` e sem glifo de
  espaco entre elas — que e onde o MuPDF inventa o espaco sintetico.

Os glifos nao tem contorno nenhum. Nao precisam: extracao de texto usa as
metricas e a `cmap`, nunca o desenho.
"""

from __future__ import annotations

import struct

import pytest

fitz = pytest.importorskip("fitz")

from aidiobook.ingest import cache  # noqa: E402
from aidiobook.ingest.pdf_reader import PdfReader  # noqa: E402
from aidiobook.library import classifier, glifos  # noqa: E402
from aidiobook.library.classifier import Amostra  # noqa: E402

# Glifos da ordem-padrao usados aqui (ver `glifos.GLIFOS_MAC`).
G = {" ": 3, "I": 44, "l": 79, "í": 116, "a": 68, "d": 71, "c": 70, "n": 81,
     "ç": 111, "ã": 109, "o": 82, "z": 93, "e": 72, "m": 80, "s": 86}

# Codigo -> glifo, renumerado em sequencia como o Ghostscript faz. O 32 e o "z":
# e o caso em que traduzir todo U+0020 pela tabela daria "z" no lugar de cada
# espaco inventado — o "cegaba2los2ojos" da Iliada.
CODIGOS = {1: " ", 2: "I", 3: "l", 4: "í", 5: "a", 6: "d", 7: "c", 8: "n",
           9: "ç", 10: "ã", 11: "o", 12: "e", 13: "m", 14: "s", 32: "z"}
LETRA_PARA_CODIGO = {v: k for k, v in CODIGOS.items()}


def _cod(texto: str) -> str:
    """Texto -> string hexa do `Tj`, com os codigos renumerados."""
    return "".join(f"{LETRA_PARA_CODIGO[c]:02x}" for c in texto)


# --------------------------------------------------------------------------- #
#  Fabrica de fonte TrueType minima
# --------------------------------------------------------------------------- #
def _ttf(codigo_para_gid: dict[int, int], n_glifos: int = 200) -> bytes:
    head = struct.pack(
        ">IIIIHHqqhhhhHHhhh",
        0x00010000, 0x00010000, 0, 0x5F0F3CF5, 0, 1000, 0, 0,
        0, -200, 1000, 800, 0, 8, 2, 0, 0,
    )
    hhea = struct.pack(
        ">IhhhHhhhhhhhhhhhH",
        0x00010000, 800, -200, 0, 1000, 0, 0, 1000, 1, 0, 0, 0, 0, 0, 0, 0, n_glifos,
    )
    maxp = struct.pack(">IH", 0x00010000, n_glifos) + struct.pack(">13H", *([0] * 6 + [2] + [0] * 6))
    hmtx = struct.pack(f">{2 * n_glifos}h", *([500, 0] * n_glifos))
    loca = struct.pack(f">{n_glifos + 1}H", *([0] * (n_glifos + 1)))
    glyf = b"\0\0\0\0"
    ids = bytes(codigo_para_gid.get(c, 0) for c in range(256))
    cmap = struct.pack(">HHHHI", 0, 1, 1, 0, 12) + struct.pack(">HHH", 0, 262, 0) + ids
    post = struct.pack(">IIhhIIIII", 0x00030000, 0, -100, 50, 0, 0, 0, 0, 0)
    tabelas = sorted({"head": head, "hhea": hhea, "maxp": maxp, "hmtx": hmtx,
                      "loca": loca, "glyf": glyf, "cmap": cmap, "post": post}.items())
    n = len(tabelas)
    corpo = b""
    diretorio = b""
    deslocamento = 12 + 16 * n
    for tag, dados in tabelas:
        diretorio += struct.pack(">4sIII", tag.encode(), 0, deslocamento + len(corpo), len(dados))
        corpo += dados + b"\0" * (-len(dados) % 4)
    return struct.pack(">IHHHH", 0x00010000, n, 128, 3, n * 16 - 128) + diretorio + corpo


def _pdf_quebrado(caminho, linhas_conteudo: list[str], *, primeiro_codigo: int = 1) -> None:
    """Um PDF com a doenca do Ghostscript 7.05. Ver o topo do arquivo."""
    doc = fitz.open()
    pagina = doc.new_page(width=420, height=300)
    mapa = {c: G[letra] for c, letra in CODIGOS.items()}
    fonte_bin = _ttf(mapa)

    ff = doc.get_new_xref()
    doc.update_object(ff, f"<< /Length1 {len(fonte_bin)} >>")
    doc.update_stream(ff, fonte_bin)
    fd = doc.get_new_xref()
    doc.update_object(
        fd,
        "<< /Type /FontDescriptor /FontName /DAMLFY+TTE1A02240t00 /Flags 4 "
        "/FontBBox [0 -200 1000 800] /ItalicAngle 0 /Ascent 800 /Descent -200 "
        f"/CapHeight 700 /StemV 80 /FontFile2 {ff} 0 R >>",
    )
    larguras = " ".join("500" for _ in range(primeiro_codigo, 33))
    fonte = doc.get_new_xref()
    doc.update_object(
        fonte,
        "<< /Type /Font /Subtype /TrueType /BaseFont /DAMLFY+TTE1A02240t00 "
        f"/FirstChar {primeiro_codigo} /LastChar 32 /Widths [{larguras}] "
        f"/FontDescriptor {fd} 0 R >>",
    )
    doc.xref_set_key(pagina.xref, "Resources", f"<< /Font << /F1 {fonte} 0 R >> >>")

    y = 250
    corpo = []
    for ln in linhas_conteudo:
        corpo.append(f"BT /F1 12 Tf 20 {y} Td {ln} ET")
        y -= 20
    conteudo = doc.get_new_xref()
    doc.update_object(conteudo, "<< >>")
    doc.update_stream(conteudo, "\n".join(corpo).encode("latin-1"))
    doc.xref_set_key(pagina.xref, "Contents", f"{conteudo} 0 R")
    doc.save(str(caminho))
    doc.close()


LINHAS = [
    # Linha comum: o espaco e um glifo de verdade (codigo 1 -> glifo 3).
    f"<{_cod('Ilíada canção')}> Tj",
    # Linha "justificada": duas palavras posicionadas, SEM glifo de espaco
    # entre elas, com o codigo 32 ("z") no MEIO da segunda. Dois detalhes
    # medidos, nao escolhidos: com o 32 no INICIO da palavra o MuPDF ja o le
    # como espaco e nao inventa outro; e vao acima de ~0,9 em vira linha nova.
    # 400 milesimos (0,4 em) e o vao tipico das linhas justificadas da Iliada.
    f"[<{_cod('dança')}> -400 <{_cod('doze')}>] TJ",
]


@pytest.fixture
def pdf_quebrado(tmp_path):
    caminho = tmp_path / "quebrado.pdf"
    _pdf_quebrado(caminho, LINHAS)
    return caminho


# --------------------------------------------------------------------------- #
#  A tabela e as funcoes puras
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("gid", "letra"),
    [(3, " "), (36, "A"), (61, "Z"), (68, "a"), (93, "z"), (111, "ç"), (116, "í"),
     (109, "ã"), (125, "õ"), (179, "—"), (180, "“"), (201, "Á"), (257, "đ")],
)
def test_a_tabela_mac_bate_com_a_ordem_padrao(gid, letra):
    # Pontos espalhados pela tabela inteira: um caractere a menos no meio
    # desloca todos os seguintes, e so os pontos depois do erro denunciam.
    assert glifos.letra_do_glifo(gid) == letra


def test_glifos_sem_texto_e_fora_da_tabela_nao_viram_letra():
    assert glifos.letra_do_glifo(0) is None  # .notdef
    assert glifos.letra_do_glifo(210) is None  # a maca da Apple
    assert glifos.letra_do_glifo(258) is None
    assert glifos.letra_do_glifo(-1) is None


def test_cmap_le_a_tabela_mac_da_fonte_fabricada():
    mapa = glifos.cmap_da_fonte(_ttf({1: 3, 2: 44, 32: 93}))
    assert mapa == {1: 3, 2: 44, 32: 93}


def test_fonte_malformada_nao_levanta_e_nao_inventa_tabela():
    assert glifos.cmap_da_fonte(b"isto nao e uma fonte") == {}
    assert glifos.cmap_da_fonte(b"") == {}


def test_tabela_de_letras_usa_o_codigo_cru_como_chave():
    # O MuPDF entrega `chr(codigo)`; e por ele que a traducao procura.
    assert glifos.tabela_de_letras({2: 44, 3: 79, 9: 0}) == {"\x02": "I", "\x03": "l"}


def test_plausivel_recusa_sopa_de_letras_e_aceita_idioma():
    assert glifos.plausivel("No lugar em que estamos, pai querido, que pecado recebe a pena sua")
    assert not glifos.plausivel("Xqzt brkp vwxz klmn tptp rstv bcdf ghjk lmnp qrst vwxz bcdf")
    # Pouca letra nao da pra julgar: numero de pagina, folha de rosto.
    assert glifos.plausivel("xqz 12")


def test_contar_embaralhados_conta_os_quadrados_e_nao_o_resto():
    assert glifos.contar_embaralhados("\x01\x02�") == 3
    assert glifos.contar_embaralhados("Ilíada, canção — “ok”\n\t") == 0


def _raw(*spans):
    return {"blocks": [{"type": 0, "lines": [{"bbox": (0, 0, 1, 1), "spans": list(spans)}]}]}


def _span(fonte, chars):
    return {"font": fonte, "size": 12.0, "flags": 0,
            "chars": [{"c": c, "origin": (float(x), 10.0)} for x, c in chars]}


def test_decodificar_traduz_so_a_fonte_quebrada_e_respeita_o_espaco_inventado():
    tabela = {"\x02": "I", "\x03": "l", " ": "z"}
    raw = _raw(
        _span("Quebrada", [(0, "\x02"), (5, "\x03"), (10, " "), (15, " ")]),
        _span("Helvetica", [(20, "3"), (25, "9")]),
    )
    # So o caractere em x=15 foi DESENHADO; o de x=10 e espaco sintetico.
    desenhados = {(0.0, 10.0), (5.0, 10.0), (15.0, 10.0)}
    dados, trocados = glifos.decodificar(raw, {"Quebrada": tabela}, desenhados)
    spans = dados["blocks"][0]["lines"][0]["spans"]
    assert spans[0]["text"] == "Il z"
    assert spans[1]["text"] == "39"  # fonte boa passa intocada
    assert trocados == 3
    assert all("chars" not in s and "_cru" not in s for s in spans)


def test_decodificar_recusa_resultado_sem_cara_de_idioma_e_devolve_o_cru():
    # Fonte que nao segue a ordem-padrao: as "letras" saem, mas sem sentido.
    tabela = {chr(i): c for i, c in enumerate("xqztbrkpvwklmn", start=1)}
    chars = [(i * 5, chr(1 + i % 14)) for i in range(60)]
    raw = _raw(_span("Quebrada", chars))
    desenhados = {(float(x), 10.0) for x, _ in chars}
    dados, trocados = glifos.decodificar(raw, {"Quebrada": tabela}, desenhados)
    texto = dados["blocks"][0]["lines"][0]["spans"][0]["text"]
    assert trocados == 0
    assert texto == "".join(c for _, c in chars)  # os quadrados continuam la


def test_codigo_de_controle_sem_glifo_some_em_vez_de_virar_quadrado():
    raw = _raw(_span("Quebrada", [(0, "\x02"), (5, "\x1f")]))
    dados, _ = glifos.decodificar(raw, {"Quebrada": {"\x02": "I"}}, {(0.0, 10.0), (5.0, 10.0)})
    assert dados["blocks"][0]["lines"][0]["spans"][0]["text"] == "I"


# --------------------------------------------------------------------------- #
#  O PDF fabricado, de ponta a ponta
# --------------------------------------------------------------------------- #
def test_o_pdf_fabricado_reproduz_o_defeito(pdf_quebrado):
    # Sem isto, os testes abaixo poderiam passar contra um PDF que nem esta
    # doente — e nao provariam nada.
    with fitz.open(pdf_quebrado) as doc:
        cru = doc[0].get_text()
    assert glifos.contar_embaralhados(cru) >= 10
    assert "Ilíada" not in cru


def test_o_pdf_fabricado_tem_espaco_inventado_na_linha_justificada(pdf_quebrado):
    # O caso que separa a solucao certa da ingenua: se o MuPDF nao inventasse
    # o espaco aqui, o teste do "dança doze" nao discriminaria nada.
    with fitz.open(pdf_quebrado) as doc:
        pg = doc[0]
        normal = pg.get_text("rawdict")
        sem = pg.get_text("rawdict", flags=fitz.TEXTFLAGS_RAWDICT | fitz.TEXT_INHIBIT_SPACES)

    def contar(raw):
        return sum(len(s["chars"]) for b in raw["blocks"] if b["type"] == 0
                   for ln in b["lines"] for s in ln["spans"])

    assert contar(normal) > contar(sem)


def test_decodificador_recupera_o_texto_da_pagina(pdf_quebrado):
    with fitz.open(pdf_quebrado) as doc:
        texto = glifos.Decodificador(doc).texto_da_pagina(doc[0])
    linhas = [ln.strip() for ln in texto.splitlines() if ln.strip()]
    assert linhas[0] == "Ilíada canção"
    # O espaco inventado ficou espaco, e o codigo 32 virou "z". A traducao
    # ingenua (todo U+0020 pela tabela) daria "dançazdoze" — o "2" da Iliada.
    assert linhas[1] == "dança doze"


def test_leitor_de_pdf_entrega_frases_legiveis_e_registra_o_diagnostico(pdf_quebrado):
    doc = PdfReader().ler(pdf_quebrado, book_id="teste")
    texto = " ".join(s.text for _, _, s in doc.sentencas())
    assert "Ilíada canção" in texto
    assert "dança doze" in texto
    assert glifos.contar_embaralhados(texto) == 0
    assert doc.diagnostico.get("glifos_recuperados", 0) > 0


def test_classificador_ve_o_texto_recuperado_e_nao_o_cru(pdf_quebrado):
    a = classifier.analisar(pdf_quebrado)
    assert a.amostra.chars_embaralhados == 0
    assert a.veredito.classe != "ilegivel"


def test_fonte_com_codigos_normais_nao_e_tratada_como_quebrada(tmp_path):
    # A Wingdings do Hamlet: sem tabela de letras, mas comecando no 32. Trata-la
    # como renumerada mudava o texto de um livro bom ("ò Hamlet").
    caminho = tmp_path / "simbolos.pdf"
    _pdf_quebrado(caminho, [f"<{_cod('zz')}> Tj"], primeiro_codigo=32)
    with fitz.open(caminho) as doc:
        assert glifos.Decodificador(doc).fontes_quebradas(doc[0]) == {}


def test_pagina_sem_fonte_quebrada_sai_identica_ao_get_text(tmp_path):
    # A regra que protege o resto do acervo: o `ord` de cada frase e o endereco
    # do audio ja sintetizado. Livro bom nao pode mudar nem um byte.
    caminho = tmp_path / "bom.pdf"
    doc = fitz.open()
    pg = doc.new_page()
    pg.insert_text((72, 72), "Um livro bom, com acentuação e tudo.")
    pg.insert_text((72, 100), "Segunda linha — com travessão.")
    doc.save(str(caminho))
    doc.close()
    with fitz.open(caminho) as doc:
        pg = doc[0]
        dados, trocados = glifos.Decodificador(doc).dict_da_pagina(pg)
        assert trocados == 0
        assert dados == pg.get_text("dict")
        assert glifos.Decodificador(doc).texto_da_pagina(pg) == pg.get_text()


class _Espiao:
    """Uma pagina que anota cada `get_text` pedido e repassa o resto."""

    def __init__(self, pagina):
        self._pagina = pagina
        self.pedidos: list[str] = []

    def get_text(self, modo, *a, **k):
        self.pedidos.append(modo)
        return self._pagina.get_text(modo, *a, **k)

    def __getattr__(self, nome):
        return getattr(self._pagina, nome)


def test_pagina_sem_fonte_quebrada_nem_passa_pela_recuperacao(tmp_path):
    # O teste acima nao basta: sem fonte quebrada, o caminho de recuperacao
    # remonta o MESMO texto neste fixture, e ele passa com o atalho removido
    # (pego por `scripts/mutacoes.py`). O que a regra protege e que livro bom
    # NAO ENTRA na recuperacao — nem as duas extracoes `rawdict` por pagina,
    # nem qualquer diferenca entre elas e o `dict` que os `ord` ja usam.
    caminho = tmp_path / "bom.pdf"
    doc = fitz.open()
    doc.new_page().insert_text((72, 72), "Um livro bom, com acentuação e tudo.")
    doc.save(str(caminho))
    doc.close()
    with fitz.open(caminho) as doc:
        pg = _Espiao(doc[0])
        glifos.Decodificador(doc).dict_da_pagina(pg)
        assert pg.pedidos == ["dict"]


# --------------------------------------------------------------------------- #
#  O classificador e a classe nova
# --------------------------------------------------------------------------- #
def test_texto_embaralhado_e_ilegivel_antes_de_qualquer_outra_regra():
    # Era assim que A Iliada virava `tecnico`: muito texto e "99% nao-alfabetico".
    a = Amostra(paginas_total=600, paginas_amostradas=5, chars=7000, chars_uteis=6000,
                chars_nao_alfa=5900, chars_embaralhados=5500, bytes_arquivo=3_000_000)
    v = classifier.classificar(a)
    assert v.classe == "ilegivel"
    assert "letra" in v.motivo


def test_pouco_codigo_cru_nao_condena_o_livro():
    a = Amostra(paginas_total=600, paginas_amostradas=5, chars=7000, chars_uteis=6000,
                chars_nao_alfa=300, chars_embaralhados=8, bytes_arquivo=3_000_000)
    assert classifier.classificar(a).classe == "prosa"


def test_ilegivel_e_classe_conhecida_e_nao_narravel():
    assert "ilegivel" in classifier.CLASSES
    assert "ilegivel" not in classifier.NARRAVEIS


# --------------------------------------------------------------------------- #
#  O cache: invalidacao cirurgica
# --------------------------------------------------------------------------- #
def _dados_cache(texto: str, **extra) -> dict:
    return {"book_id": "abc", "caps": [{"i": 0, "t": "", "b": [
        {"i": 0, "k": "para", "t": texto, "p": 0, "s": [[0, texto, texto, "pt", 0]]}]}], **extra}


def test_cache_antigo_com_texto_embaralhado_e_descartado():
    assert cache._quebrado_de_antes_dos_glifos(_dados_cache("\x02\x03\x04\x05 \x06\x07"))


def test_cache_antigo_com_texto_bom_e_mantido():
    # Os outros 500 livros: o cache deles continua valendo, e o audio tambem.
    assert not cache._quebrado_de_antes_dos_glifos(_dados_cache("Um texto perfeitamente bom."))


def test_cache_novo_nunca_e_descartado_mesmo_com_lixo():
    # Gravado JA com a recuperacao: e o melhor que da. Descartar faria o livro
    # reparsear (e perder o audio) toda vez que abrisse.
    dados = _dados_cache("\x02\x03\x04", glifos=cache.GLIFOS)
    assert not cache._quebrado_de_antes_dos_glifos(dados)


def test_cache_de_ocr_nunca_e_descartado():
    # Livro OCRado: o cache e a UNICA copia do texto (ver o topo do cache.py).
    assert not cache._quebrado_de_antes_dos_glifos(_dados_cache("\x02\x03\x04", ocr=True))


def test_ler_descarta_parse_e_audio_do_livro_quebrado_e_so_dele(tmp_path):
    import gzip
    import json

    from aidiobook import paths

    raiz = tmp_path / "parse"
    raiz.mkdir()
    origem = cache.caminho_de("abc", raiz=raiz)
    with gzip.open(origem, "wt", encoding="utf-8") as fh:
        json.dump(_dados_cache("\x02\x03\x04\x05 \x06\x07"), fh)
    audio = paths.dir_cache_audio()
    (audio / "abc" / "perfil-p3").mkdir(parents=True)
    (audio / "abc" / "perfil-p3" / "cap0000.pcm").write_bytes(b"x")
    (audio / "outro" / "perfil-p3").mkdir(parents=True)
    (audio / "outro" / "perfil-p3" / "cap0000.pcm").write_bytes(b"x")

    assert cache.ler("abc", raiz=raiz) is None
    assert not origem.exists()
    assert not (audio / "abc").exists()
    assert (audio / "outro" / "perfil-p3" / "cap0000.pcm").exists()


@pytest.mark.parametrize("ruim", ["..", "../x", "a/b", "a\\b", ""])
def test_descartar_audio_recusa_book_id_que_viraria_outro_caminho(ruim):
    from aidiobook import paths

    vitima = paths.dir_cache_audio() / "vitima"
    vitima.mkdir(parents=True)
    cache.descartar_audio(ruim)
    assert vitima.exists()
