"""Os MP3 guardados pra ouvir depois, e a pasta que a poda nunca toca.

O criterio que este arquivo defende e um so, dito por ele: "meu medo e o
programa ficar grande demais em HD, ou sair espalhando arquivo pelo PC todo".
A resposta tem duas metades, e as duas precisam de teste porque as duas ja
falharam de formas invisiveis:

1. O que o programa narra sozinho **e podado** (e ate aqui nao era, com o app
   aberto: o unico chamador de `podar()` era o fim do `render` da linha de
   comando).
2. O que ele mandou guardar **nunca** e podado — nem por engano de `chave`, nem
   por estouro de teto.
"""

from __future__ import annotations

import pytest

from aidiobook import paths
from aidiobook.player import audiocache, export

# Os dados de todo teste vivem em `tmp_path` pela fixture da `conftest.py` — e
# um teste de APAGAR pasta e o pior lugar possivel pra descobrir que isso
# falhou. Aqui a garantia importa o dobro.

BOOK = "a" * 64
OUTRO = "b" * 64


@pytest.fixture
def mp3(tmp_path):
    p = tmp_path / "origem.mp3"
    p.write_bytes(b"ID3" + b"\x00" * 4096)
    return p


# --------------------------------------------------------------------------- #
#  Nomes de arquivo
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("cru", "esperado"),
    [
        ("O Prólogo", "O Prólogo"),  # acento fica: NTFS e UTF-16 e ele le portugues
        ('Cap: 1 <a/b> "x"?', "Cap 1 ab x"),
        ("   espacos   demais   ", "espacos demais"),
        ("termina com ponto...", "termina com ponto"),
        ("", "sem titulo"),
        ("CON", "sem titulo"),  # reservado no Windows
        ("nul.mp3", "sem titulo"),  # reservado mesmo com extensao
    ],
)
def test_sanear_tira_so_o_que_o_windows_recusa(cru, esperado):
    assert export.sanear(cru) == esperado


def test_nome_do_arquivo_e_pra_humano_e_nao_cap0003(mp3):
    destino = export.guardar(
        mp3, book_id=BOOK, titulo_livro="Os Capelinos", idx=3, titulo_capitulo="O Prólogo"
    )
    # O destino declarado disto e o celular. `cap0003.mp3` la e indistinguivel
    # de qualquer outro livro.
    assert destino.name == "04 - O Prólogo.mp3"
    assert destino.parent.name == "Os Capelinos"


def test_sem_titulo_de_capitulo_o_numero_basta(mp3):
    """Livro fechado nao tem titulo de capitulo — guardar tem que funcionar."""
    destino = export.guardar(mp3, book_id=BOOK, titulo_livro="Os Capelinos", idx=0)
    assert destino.name == "01.mp3"


def test_dois_livros_de_mesmo_titulo_nao_se_atropelam(mp3):
    a = export.guardar(mp3, book_id=BOOK, titulo_livro="Anônimo", idx=0)
    b = export.guardar(mp3, book_id=OUTRO, titulo_livro="Anônimo", idx=0)
    # Cair na mesma pasta faria o `livro.json` de um sobrescrever o do outro, e
    # um dos dois perderia o vinculo com seus proprios arquivos.
    assert a.parent != b.parent
    assert {lv.book_id for lv in export.listar()} == {BOOK, OUTRO}


# --------------------------------------------------------------------------- #
#  Guardar, listar, apagar
# --------------------------------------------------------------------------- #
def test_guardar_copia_e_nao_move(mp3):
    export.guardar(mp3, book_id=BOOK, titulo_livro="X", idx=0)
    # Mover tiraria o arquivo de baixo do player, que le do cache.
    assert mp3.exists()


def test_guardar_de_novo_com_titulo_melhor_nao_deixa_duplicata(mp3):
    export.guardar(mp3, book_id=BOOK, titulo_livro="X", idx=3)
    export.guardar(mp3, book_id=BOOK, titulo_livro="X", idx=3, titulo_capitulo="O Prólogo")
    livro = export.por_id(BOOK)
    assert livro is not None
    assert livro.capitulos == {3: "04 - O Prólogo.mp3"}
    assert sorted(p.name for p in livro.pasta.glob("*.mp3")) == ["04 - O Prólogo.mp3"]


def test_apagar_o_ultimo_capitulo_leva_a_pasta_junto(mp3):
    destino = export.guardar(mp3, book_id=BOOK, titulo_livro="X", idx=0)
    pasta = destino.parent
    assert export.apagar(BOOK, 0) == 4099
    # Pasta vazia com um `livro.json` orfao contraria o proposito de ele abrir
    # isto no Explorer e entender o que tem ali.
    assert not pasta.exists()
    assert export.listar() == []


def test_arquivo_apagado_por_fora_some_da_lista(mp3):
    destino = export.guardar(mp3, book_id=BOOK, titulo_livro="X", idx=0)
    export.guardar(mp3, book_id=BOOK, titulo_livro="X", idx=1)
    destino.unlink()  # ele apagou pelo Explorer
    livro = export.por_id(BOOK)
    assert livro is not None
    # Oferecer "ouvir" um arquivo que sumiu e pior do que nao listar.
    assert list(livro.capitulos) == [1]


def test_arquivo_que_sumiu_deixa_rastro_no_log(mp3, caplog):
    """Sumir da tela em silencio ja custou uma investigacao.

    Em 2026-09-27 a tela dele mostrou "nada guardado ainda" com 48 MB no disco
    e o `livro.json` intacto, e nao houve como reproduzir. Se um nome que esta
    no indice nao existir no disco, agora fica registrado: um livro inteiro
    desaparecer da tela nao pode ser um evento sem nenhuma linha em lugar
    nenhum.
    """
    destino = export.guardar(mp3, book_id=BOOK, titulo_livro="X", idx=0)
    destino.unlink()
    with caplog.at_level("WARNING"):
        export.listar()
    assert any("nao esta la" in r.getMessage() for r in caplog.records)


def test_indice_corrompido_nao_derruba_a_listagem(mp3):
    destino = export.guardar(mp3, book_id=BOOK, titulo_livro="X", idx=0)
    (destino.parent / export.INDICE).write_text("{isto nao e json", encoding="utf-8")
    assert export.listar() == []  # ignora a pasta, nao explode


def test_book_id_invalido_nao_vira_caminho(mp3):
    with pytest.raises(ValueError, match="book_id"):
        export.guardar(mp3, book_id="../../etc", titulo_livro="X", idx=0)


def test_caminho_guardado_recusa_book_id_torto():
    assert export.caminho_guardado("..", 0) is None
    assert export.caminho_guardado(BOOK, -1) is None


# --------------------------------------------------------------------------- #
#  A separacao das duas pastas — o ponto do desenho
# --------------------------------------------------------------------------- #
def test_a_poda_do_cache_nao_encosta_no_que_ele_guardou(mp3):
    """O teste que o desenho inteiro existe pra passar.

    `podar()` varre `cache/audio`; `export/` fica fora dessa arvore, entao o
    isolamento e por construcao e nao por uma checagem que alguem pode
    esquecer. Este teste e o que denuncia se alguem mudar a raiz da poda.
    """
    guardado = export.guardar(mp3, book_id=BOOK, titulo_livro="Os Capelinos", idx=0)

    # Um capitulo qualquer no cache, pra poda ter o que fazer.
    cache = paths.dir_cache_audio() / BOOK / "voz-p1"
    cache.mkdir(parents=True)
    (cache / "cap0000.mp3").write_bytes(b"\x00" * 8192)

    poda = audiocache.podar(0)  # teto zero: apaga tudo que pode

    assert poda.mp3_apagados == 1
    assert not (cache / "cap0000.mp3").exists()
    assert guardado.exists(), "a poda levou o que ele mandou guardar"


def test_export_fica_dentro_da_pasta_de_dados_do_app():
    """"Nao sair espalhando arquivo pelo PC" — a promessa virando assercao."""
    export.raiz().relative_to(paths.dados_usuario())
