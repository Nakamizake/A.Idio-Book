"""Testes do scanner e do catalogo — em `tmp_path`, sem tocar no acervo real.

O acervo dele fica numa pasta de rede e e READ-ONLY para este projeto. Nenhum
teste pode depender dela; o teste que usa livro de verdade fica marcado
`@pytest.mark.livros` e fora do default (ver pyproject.toml).
"""

from __future__ import annotations

import time

import pytest

from aidiobook.library.catalog import Catalogo, Livro, Progresso
from aidiobook.library.scanner import book_id, escanear, varrer

EXTS = [".pdf", ".epub", ".txt"]


@pytest.fixture
def acervo(tmp_path):
    """Uma mini-biblioteca com a mesma forma da dele: livros + lixo + pasta de HQ."""
    (tmp_path / "Ficcao").mkdir()
    (tmp_path / "Ficcao" / "1-A Queda dos Anjos.txt").write_text(
        "Era uma vez. " * 500, encoding="utf-8"
    )
    (tmp_path / "Ficcao" / "capa.jpg").write_bytes(b"\xff\xd8\xff" * 100)
    (tmp_path / "Ficcao" / "notas.doc").write_bytes(b"x" * 50)

    # Conteudo distinto por volume de proposito: arquivos identicos ativariam
    # a deduplicacao por book_id e o teste mediria outra coisa. A duplicata
    # tem teste proprio (test_copias_identicas_...).
    (tmp_path / "Berserk").mkdir()
    for i in range(20):
        (tmp_path / "Berserk" / f"v{i:02d}.txt").write_text(f"panel {i}", encoding="utf-8")
    (tmp_path / "Berserk" / "extra").mkdir()
    (tmp_path / "Berserk" / "extra" / "art.txt").write_text("panel extra", encoding="utf-8")

    (tmp_path / "Tecnico").mkdir()
    (tmp_path / "Tecnico" / "manual.txt").write_text("f(x) = 2*x + 1; " * 400, encoding="utf-8")
    return tmp_path


def caminhos(gerador):
    return sorted(a.caminho.name for a in gerador)


# --------------------------------------------------------------------------- #
#  varrer()
# --------------------------------------------------------------------------- #
def test_filtra_por_extensao(acervo):
    nomes = caminhos(varrer([acervo], extensoes=EXTS))
    assert "capa.jpg" not in nomes
    assert "notas.doc" not in nomes
    assert "1-A Queda dos Anjos.txt" in nomes


def test_poda_pasta_ignorada_inteira(acervo):
    """A poda tem que acontecer ANTES de descer: a subpasta tambem some."""
    nomes = caminhos(varrer([acervo], extensoes=EXTS, ignorar=["Berserk*"]))
    assert not any(n.startswith("v") for n in nomes)
    assert "art.txt" not in nomes
    assert "manual.txt" in nomes


def test_ignorar_e_case_insensitive(acervo):
    nomes = caminhos(varrer([acervo], extensoes=EXTS, ignorar=["berserk"]))
    assert not any(n.startswith("v") for n in nomes)


def test_ignorar_vazio_traz_tudo(acervo):
    assert len(caminhos(varrer([acervo], extensoes=EXTS))) == 23


def test_raizes_aninhadas_nao_duplicam(acervo):
    nomes = caminhos(varrer([acervo, acervo / "Ficcao"], extensoes=EXTS))
    assert nomes.count("1-A Queda dos Anjos.txt") == 1


def test_pasta_inexistente_nao_derruba(acervo, caplog):
    nomes = caminhos(varrer([acervo / "nao-existe", acervo / "Tecnico"], extensoes=EXTS))
    assert nomes == ["manual.txt"]


def test_resource_fork_do_mac_e_ignorado(acervo):
    """"._Livro.pdf": 6 destes vieram no CD do Photoshop CS4 do acervo dele,
    e dois quebravam o PyMuPDF com WARNING no log."""
    (acervo / "Ficcao" / "._A Queda dos Anjos.txt").write_bytes(b"\x00\x05\x16\x07mac")
    assert "._A Queda dos Anjos.txt" not in caminhos(varrer([acervo], extensoes=EXTS))


def test_arquivo_vazio_e_ignorado(acervo):
    """Nao e frescura: o book_id so olha tamanho e conteudo, entao TODO arquivo
    de 0 byte gera o mesmo hash. Deixa-los passar faria arquivos vazios sem
    relacao nenhuma colapsarem entre si como copias do mesmo livro."""
    (acervo / "Ficcao" / "vazio.txt").write_bytes(b"")
    assert "vazio.txt" not in caminhos(varrer([acervo], extensoes=EXTS))


def test_extensao_aceita_com_e_sem_ponto(acervo):
    assert caminhos(varrer([acervo / "Tecnico"], extensoes=["txt"])) == ["manual.txt"]


# --------------------------------------------------------------------------- #
#  book_id
# --------------------------------------------------------------------------- #
def test_book_id_estavel_entre_leituras(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("conteudo", encoding="utf-8")
    assert book_id(f) == book_id(f)


def test_book_id_sobrevive_a_renomear(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("conteudo do livro", encoding="utf-8")
    antes = book_id(f)
    novo = tmp_path / "outro nome.txt"
    f.rename(novo)
    assert book_id(novo) == antes


def test_book_id_muda_com_o_conteudo(tmp_path):
    a, b = tmp_path / "a.txt", tmp_path / "b.txt"
    a.write_text("um", encoding="utf-8")
    b.write_text("dois", encoding="utf-8")
    assert book_id(a) != book_id(b)


def test_book_id_de_arquivo_grande_usa_as_duas_pontas(tmp_path):
    """Arquivos que so diferem no fim tem que ter ids diferentes."""
    grande = 3 * 1024 * 1024
    a, b = tmp_path / "a.bin", tmp_path / "b.bin"
    a.write_bytes(b"\x00" * grande + b"FIM-A")
    b.write_bytes(b"\x00" * grande + b"FIM-B")
    assert book_id(a) != book_id(b)


# --------------------------------------------------------------------------- #
#  escanear() + catalogo
# --------------------------------------------------------------------------- #
@pytest.fixture
def catalogo(tmp_path):
    with Catalogo(tmp_path / "cat.db") as c:
        yield c


def test_scan_classifica_e_grava(acervo, catalogo):
    res = escanear(catalogo, [acervo], extensoes=EXTS, ignorar=["Berserk*"])
    assert res.encontrados == 2
    assert res.novos == 2
    classes = {livro.titulo: livro.classe for livro in catalogo.listar(incluir_ausentes=True)}
    assert classes["A Queda dos Anjos"] == "prosa"
    assert classes["manual"] == "tecnico"


def test_pasta_fora_do_ar_NAO_marca_o_acervo_como_sumido(acervo, catalogo, tmp_path):
    """O defeito mais caro desta rodada, e o mais silencioso.

    O acervo dele mora numa pasta de rede que vive caindo. `marcar_ausentes`
    marca o que esta sob as raizes varridas e nao foi visto — e uma raiz que
    nao abriu nao viu nada. Passando-a assim mesmo, mandar "procurar livros"
    com o PC dele desligado esvaziava a biblioteca inteira, sem erro nenhum na
    tela ligando uma coisa a outra.
    """
    escanear(catalogo, [acervo], extensoes=EXTS, ignorar=["Berserk*"])
    vivos = len(catalogo.listar())
    assert vivos == 2

    # Mesmas raizes, mas uma delas sumiu entre um scan e outro.
    sumida = tmp_path / "share-que-caiu"
    res = escanear(catalogo, [acervo, sumida], extensoes=EXTS, ignorar=["Berserk*"])

    assert res.inacessiveis == [str(sumida)], "a tela precisa saber QUAL pasta faltou"
    assert res.ausentes == 0
    assert len(catalogo.listar()) == vivos, "a pasta que caiu levou o acervo junto"


def test_o_que_some_de_uma_pasta_QUE_ABRIU_continua_virando_ausente(acervo, catalogo):
    """O contrapeso do teste acima: pular ausentes demais seria o outro erro."""
    escanear(catalogo, [acervo], extensoes=EXTS, ignorar=["Berserk*"])
    (acervo / "Tecnico" / "manual.txt").unlink()
    res = escanear(catalogo, [acervo], extensoes=EXTS, ignorar=["Berserk*"])
    assert res.ausentes == 1


def test_segundo_scan_nao_reanalisa(acervo, catalogo):
    escanear(catalogo, [acervo], extensoes=EXTS)
    res = escanear(catalogo, [acervo], extensoes=EXTS)
    assert res.inalterados == res.encontrados
    assert res.analisados == 0


def test_tudo_forca_reanalise(acervo, catalogo):
    escanear(catalogo, [acervo], extensoes=EXTS)
    res = escanear(catalogo, [acervo], extensoes=EXTS, incremental=False)
    assert res.inalterados == 0
    assert res.analisados == res.encontrados


def test_arquivo_alterado_e_reanalisado(acervo, catalogo):
    escanear(catalogo, [acervo], extensoes=EXTS, ignorar=["Berserk*"])
    alvo = acervo / "Tecnico" / "manual.txt"
    alvo.write_text("Agora virou prosa de verdade. " * 400, encoding="utf-8")
    res = escanear(catalogo, [acervo], extensoes=EXTS, ignorar=["Berserk*"])
    assert res.atualizados == 1
    assert catalogo.por_caminho(alvo).classe == "prosa"


def test_renomear_nao_cria_livro_novo(acervo, catalogo):
    escanear(catalogo, [acervo], extensoes=EXTS, ignorar=["Berserk*"])
    antes = catalogo.total()
    alvo = acervo / "Ficcao" / "1-A Queda dos Anjos.txt"
    novo = acervo / "Ficcao" / "A Queda dos Anjos (revisado).txt"
    alvo.rename(novo)
    res = escanear(catalogo, [acervo], extensoes=EXTS, ignorar=["Berserk*"])
    assert res.movidos == 1
    assert res.novos == 0
    assert catalogo.total() == antes
    assert catalogo.por_caminho(novo) is not None


def test_copias_identicas_contam_como_duplicata_nao_como_livro_novo(acervo, catalogo):
    """O mesmo livro em duas pastas aparece UMA vez na biblioteca.

    E preciso separar isto de "movido": ambos chegam como caminho novo com
    conteudo conhecido. A pergunta que decide e se o original ainda existe.
    """
    original = acervo / "Ficcao" / "1-A Queda dos Anjos.txt"
    (acervo / "Para ler").mkdir()
    copia = acervo / "Para ler" / "A Queda dos Anjos.txt"
    copia.write_text(original.read_text(encoding="utf-8"), encoding="utf-8")

    res = escanear(catalogo, [acervo], extensoes=EXTS, ignorar=["Berserk*"])
    assert res.encontrados == 3
    assert res.duplicados == 1
    assert res.movidos == 0
    assert len([b for b in catalogo.listar() if b.classe == "prosa"]) == 1


def test_duplicata_continua_estavel_no_segundo_scan(acervo, catalogo):
    """Duplicata nao pode virar 'movido' toda vez que ele escaneia."""
    original = acervo / "Ficcao" / "1-A Queda dos Anjos.txt"
    copia = acervo / "Ficcao" / "copia.txt"
    copia.write_text(original.read_text(encoding="utf-8"), encoding="utf-8")
    escanear(catalogo, [acervo], extensoes=EXTS, ignorar=["Berserk*"])
    res = escanear(catalogo, [acervo], extensoes=EXTS, ignorar=["Berserk*"])
    assert res.movidos == 0
    assert res.duplicados == 1
    assert res.ausentes == 0


def test_arquivo_sumido_vira_ausente_e_nao_e_apagado(acervo, catalogo):
    """Perder o progresso porque um HD estava desligado seria inaceitavel."""
    escanear(catalogo, [acervo], extensoes=EXTS, ignorar=["Berserk*"])
    total = catalogo.total()
    (acervo / "Tecnico" / "manual.txt").unlink()
    res = escanear(catalogo, [acervo], extensoes=EXTS, ignorar=["Berserk*"])
    assert res.ausentes == 1
    assert catalogo.total(incluir_ausentes=True) == total
    assert len(catalogo.listar(incluir_ausentes=False)) == total - 1


def test_arquivo_que_volta_deixa_de_ser_ausente(acervo, catalogo):
    escanear(catalogo, [acervo], extensoes=EXTS, ignorar=["Berserk*"])
    alvo = acervo / "Tecnico" / "manual.txt"
    guardado = alvo.read_text(encoding="utf-8")
    alvo.unlink()
    escanear(catalogo, [acervo], extensoes=EXTS, ignorar=["Berserk*"])
    alvo.write_text(guardado, encoding="utf-8")
    escanear(catalogo, [acervo], extensoes=EXTS, ignorar=["Berserk*"])
    assert catalogo.por_caminho(alvo).ausente == 0


def test_escanear_uma_pasta_nao_some_com_a_outra(acervo, catalogo):
    """Escanear so `Ficcao` nao pode marcar o resto do acervo como sumido."""
    escanear(catalogo, [acervo], extensoes=EXTS, ignorar=["Berserk*"])
    res = escanear(catalogo, [acervo / "Ficcao"], extensoes=EXTS)
    assert res.ausentes == 0
    assert catalogo.por_caminho(acervo / "Tecnico" / "manual.txt").ausente == 0


def test_ignorar_e_so_otimizacao_nao_muda_veredito(acervo, catalogo, tmp_path):
    """Apontar pra pasta sem lista de ignorados tem que dar a MESMA classe.

    E a garantia de que nada depende do nome da pasta: se ele apontar o app
    pra um acervo novo, a classificacao continua valendo.
    """
    escanear(catalogo, [acervo], extensoes=EXTS, ignorar=["Berserk*"])
    com_poda = {b.titulo: b.classe for b in catalogo.listar(incluir_ausentes=True)}

    with Catalogo(tmp_path / "outro.db") as limpo:
        escanear(limpo, [acervo], extensoes=EXTS)
        sem_poda = {b.titulo: b.classe for b in limpo.listar(incluir_ausentes=True)}

    for titulo, classe in com_poda.items():
        assert sem_poda[titulo] == classe


def test_contagem_por_classe(acervo, catalogo):
    escanear(catalogo, [acervo], extensoes=EXTS, ignorar=["Berserk*"])
    assert catalogo.contar_por_classe() == {"prosa": 1, "tecnico": 1}


# --------------------------------------------------------------------------- #
#  Catalogo isolado
# --------------------------------------------------------------------------- #
def test_gravar_preserva_criado_em(catalogo):
    catalogo.gravar(Livro(book_id="x", caminho="/a", titulo="A", criado_em=111.0))
    catalogo.gravar(Livro(book_id="x", caminho="/a", titulo="B", criado_em=time.time()))
    livro = catalogo.por_id("x")
    assert livro.titulo == "B"
    assert livro.criado_em == 111.0


def test_caminho_reaproveitado_por_outro_conteudo(catalogo):
    """Ele substituiu o arquivo por outra edicao: o antigo some, nao duplica."""
    catalogo.gravar(Livro(book_id="antigo", caminho="/livro.pdf", titulo="Edicao 1"))
    catalogo.gravar(Livro(book_id="novo", caminho="/livro.pdf", titulo="Edicao 2"))
    assert catalogo.por_caminho("/livro.pdf").book_id == "novo"
    assert catalogo.por_id("antigo").ausente == 1


def test_listar_filtra_por_classe(catalogo):
    catalogo.gravar(Livro(book_id="1", caminho="/a", titulo="A", classe="prosa"))
    catalogo.gravar(Livro(book_id="2", caminho="/b", titulo="B", classe="imagem"))
    assert [b.titulo for b in catalogo.listar(["prosa"])] == ["A"]


def test_caminho_com_underscore_nao_vira_coringa(tmp_path):
    """`_` e coringa no LIKE: sem escapar, marcar ausentes pegaria pasta errada."""
    with Catalogo(tmp_path / "c.db") as c:
        c.gravar(Livro(book_id="1", caminho=r"C:\meus_livros\a.pdf", visto_em=100.0))
        c.gravar(Livro(book_id="2", caminho=r"C:\meusXlivros\b.pdf", visto_em=100.0))
        c.marcar_ausentes([r"C:\meus_livros"], 200.0)
        assert c.por_id("1").ausente == 1
        assert c.por_id("2").ausente == 0


# --------------------------------------------------------------------------- #
#  Progresso e marcadores (esquema 2, M6)
# --------------------------------------------------------------------------- #
def test_progresso_e_upsert_e_nao_historico(catalogo):
    """Uma linha por livro: isto e "continuar de onde parou", nao um log."""
    catalogo.salvar_progresso(Progresso(book_id="x", capitulo_idx=2, frase_ord=1840))
    catalogo.salvar_progresso(Progresso(book_id="x", capitulo_idx=3, frase_ord=2100))
    assert catalogo.progresso("x").frase_ord == 2100
    assert len(catalogo.continuar()) == 0  # sem livro no catalogo, nao aparece


def test_progresso_guarda_o_texto_da_frase_pro_resgate(catalogo):
    """Os indices morrem se o parser mudar (item 15); o texto e o que sobra."""
    catalogo.salvar_progresso(Progresso(book_id="x", frase_ord=9, frase_texto="Yacob ben Matan"))
    assert catalogo.progresso("x").frase_texto == "Yacob ben Matan"


def test_progresso_de_arquivo_nunca_escaneado_e_gravado(catalogo):
    """`play <arquivo>` toca sem scan — e progresso e o que nao se perde."""
    catalogo.salvar_progresso(Progresso(book_id="fora-do-catalogo", frase_ord=7))
    assert catalogo.progresso("fora-do-catalogo").frase_ord == 7


def test_continuar_traz_o_mais_recente_primeiro_com_o_livro_junto(catalogo):
    catalogo.gravar(Livro(book_id="1", caminho="/a", titulo="Capelinos"))
    catalogo.gravar(Livro(book_id="2", caminho="/b", titulo="Ulysses"))
    catalogo.salvar_progresso(Progresso(book_id="1", capitulo_idx=4, atualizado_em=100.0))
    catalogo.salvar_progresso(Progresso(book_id="2", capitulo_idx=1, atualizado_em=200.0))
    saida = catalogo.continuar()
    assert [livro.titulo for livro, _ in saida] == ["Ulysses", "Capelinos"]
    assert saida[1][1].capitulo_idx == 4


def test_continuar_nao_some_com_livro_ausente(catalogo):
    """O HD dele vive desconectado; sumir com "Continuar" seria pior que avisar."""
    catalogo.gravar(Livro(book_id="1", caminho="/a", titulo="Capelinos", ausente=1))
    catalogo.salvar_progresso(Progresso(book_id="1", capitulo_idx=4))
    assert [livro.titulo for livro, _ in catalogo.continuar()] == ["Capelinos"]


def test_marcadores_ordenados_por_posicao_no_livro(catalogo):
    catalogo.adicionar_marcador("x", 900, "depois")
    catalogo.adicionar_marcador("x", 100, "antes")
    catalogo.adicionar_marcador("outro", 50)
    assert [m.nota for m in catalogo.marcadores("x")] == ["antes", "depois"]


def test_remover_marcador_inexistente_nao_quebra(catalogo):
    assert catalogo.remover_marcador(4242) is False


def test_banco_do_esquema_1_ganha_as_tabelas_sem_perder_books(tmp_path):
    """Ele ja tem um catalogo com 352 livros escaneados; abrir com o M6 nao
    pode custar um re-scan da rede inteira."""
    import sqlite3

    caminho = tmp_path / "antigo.db"
    con = sqlite3.connect(str(caminho))
    con.executescript(
        "CREATE TABLE meta (chave TEXT PRIMARY KEY, valor TEXT NOT NULL);"
        "CREATE TABLE books (book_id TEXT PRIMARY KEY, caminho TEXT NOT NULL,"
        " tamanho INTEGER DEFAULT 0, mtime REAL DEFAULT 0, ext TEXT DEFAULT '',"
        " titulo TEXT DEFAULT '', autor TEXT DEFAULT '', classe TEXT DEFAULT 'prosa',"
        " motivo TEXT DEFAULT '', paginas INTEGER DEFAULT 0, chars_pagina REAL DEFAULT 0,"
        " razao_nao_alfa REAL DEFAULT 0, versao_classificador INTEGER DEFAULT 0,"
        " ausente INTEGER DEFAULT 0, visto_em REAL DEFAULT 0, criado_em REAL DEFAULT 0);"
        "INSERT INTO meta VALUES('esquema','1');"
        "INSERT INTO books(book_id,caminho,titulo) VALUES('1','/a','Capelinos');"
    )
    con.commit()
    con.close()

    with Catalogo(caminho) as c:
        assert c.por_id("1").titulo == "Capelinos"  # o scan antigo sobreviveu
        c.salvar_progresso(Progresso(book_id="1", capitulo_idx=2))
        assert c.progresso("1").capitulo_idx == 2


def test_uma_pasta_QUEBRADA_nao_impede_as_OUTRAS(acervo, catalogo, tmp_path):
    """A suspeita dele: "quando tem dois paths e ele falha no primeiro, ele ta
    parece q skippando o segundo".

    A raiz ruim vem PRIMEIRO de proposito — e a ordem em que ele reproduziu.
    O acervo dele mora num share que cai, e se uma raiz fora do ar levasse as
    outras junto, ligar o PC dele passaria a ser requisito pra ler um livro que
    esta no HD local.
    """
    quebrada = tmp_path / "nao-existe"
    res = escanear(catalogo, [quebrada, acervo], extensoes=EXTS, ignorar=["Berserk*"])

    assert res.inacessiveis == [str(quebrada)]
    assert res.novos == 2, "os livros da pasta BOA tem que entrar mesmo assim"
    assert {lv.titulo for lv in catalogo.listar()} == {"A Queda dos Anjos", "manual"}


# --------------------------------------------------------------------------- #
#  A mensagem que ele leu no log (2026-09-25)
# --------------------------------------------------------------------------- #
def test_o_log_mostra_a_pasta_COMO_ELE_CONFIGUROU(catalogo, caplog):
    r"""Ele digitou `\SERVIDOR` e leu `\SERVIDOR` no log — e concluiu, com toda
    razao, que o programa tinha comido uma barra.

    Nao comeu: `\SERVIDOR` sem pasta compartilhada nao e um caminho UNC valido,
    entao o `pathlib` normaliza a barra dobrada. Reportar o que ELE escreveu e
    a diferenca entre "o programa esta com defeito" e "faltou o resto do
    caminho" — duas conclusoes muito diferentes sobre onde procurar.
    """
    import logging

    with caplog.at_level(logging.WARNING):
        list(varrer([r"\\SERVIDOR"], extensoes=EXTS))
    texto = caplog.text
    assert r"\\SERVIDOR" in texto
    assert "nome do computador" in texto, "a mensagem tem que dizer o que falta"


@pytest.mark.parametrize("raiz", [r"\\SERVIDOR", "\\\\SERVIDOR\\"])
def test_servidor_sem_pasta_compartilhada_e_explicado(raiz):
    from aidiobook.library.scanner import explicar_pasta_ruim

    dica = explicar_pasta_ruim(raiz)
    assert "nome do computador" in dica
    assert r"\\SERVIDOR\Livros" in dica, "a dica tem que mostrar a FORMA certa"


@pytest.mark.parametrize("raiz", [r"\\SERVIDOR\Livros", r"D:\Livros", "/mnt/livros", ""])
def test_caminho_plausivel_nao_ganha_dica_errada(raiz):
    """O contrapeso: dica que aparece onde nao cabe vira ruido e ensina errado."""
    from aidiobook.library.scanner import explicar_pasta_ruim

    assert explicar_pasta_ruim(raiz) == ""
