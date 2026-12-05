"""Onde os dados dele moram — e o que acontece quando nao da pra morar la.

O pedido que este arquivo defende, dito por ele em 2026-09-27: *"eu queria
centralizar tudo do app por default na pasta de instalacao dele, ou seja, n
usar nada do appdata. Isso pq eu sei q o usuario n gosta de apps q saem se
espalhando por ai"*.

Sao duas afirmacoes opostas que precisam valer ao mesmo tempo, e por isso as
duas tem teste: **por padrao nada vai pro perfil**, e **o app nao quebra**
quando a pasta de instalacao e read-only (Program Files + UAC), que e o motivo
pelo qual o `%LOCALAPPDATA%` existia desde o comeco.
"""

from __future__ import annotations

import pytest

from aidiobook import paths


@pytest.fixture
def sem_override(monkeypatch):
    """Tira o `AIDIOBOOK_DADOS` que a conftest poe em todo teste.

    Este arquivo e o unico que precisa medir a decisao de verdade — em todos os
    outros a variavel e justamente o que impede a suite de escrever no mundo.
    """
    monkeypatch.delenv(paths.ENV_DADOS, raising=False)


@pytest.fixture
def perfil(tmp_path, monkeypatch):
    """`%LOCALAPPDATA%` (e o XDG do Linux) apontando pra um lugar descartavel."""
    p = tmp_path / "perfil"
    monkeypatch.setenv("LOCALAPPDATA", str(p))
    monkeypatch.setenv("XDG_DATA_HOME", str(p))
    return p


@pytest.fixture
def instalacao(tmp_path, monkeypatch):
    """Finge uma instalacao em `tmp_path/programa` (o lugar do .exe)."""
    p = tmp_path / "programa"
    p.mkdir()
    monkeypatch.setattr(paths, "raiz_instalacao", lambda: p)
    return p


# --------------------------------------------------------------------------- #
#  O padrao: junto do programa
# --------------------------------------------------------------------------- #
def test_congelado_guarda_tudo_na_pasta_do_programa(sem_override, perfil, instalacao, monkeypatch):
    """O pedido dele, virando assercao: instalado, NADA vai pro perfil."""
    monkeypatch.setattr(paths, "congelado", lambda: True)

    assert paths.dados_usuario() == instalacao / paths.PASTA_DADOS
    assert not perfil.exists(), "criou pasta no perfil mesmo em modo portatil"


def test_do_fonte_o_padrao_continua_sendo_o_perfil(sem_override, perfil, instalacao):
    """Sem a marca, rodar do fonte NAO enche o repo de PCM.

    E o que protege esta maquina: quem desenvolve aqui ja tem centenas de MB de
    cache no perfil, e mudar isso de lugar sozinho seria o app "perdendo" o
    acervo inteiro sem ninguem pedir nada.
    """
    assert paths.dados_usuario() == perfil / paths.NOME_APP


def test_a_marca_liga_o_modo_portatil_sem_instalador(sem_override, perfil, instalacao):
    """`portatil.txt` e como ele testa daqui o que a maquina dele vai fazer."""
    (instalacao / paths.MARCA_PORTATIL).write_text("", encoding="utf-8")

    assert paths.modo_portatil()
    assert paths.dados_usuario() == instalacao / paths.PASTA_DADOS


def test_tudo_que_o_app_escreve_fica_debaixo_da_pasta_do_programa(
    sem_override, perfil, instalacao, monkeypatch
):
    """Nao basta a raiz estar la: "nao sair espalhando" e sobre TODAS as pastas.

    Cache de audio, texto, log, MP3 guardado e preferencia — o mapa inteiro que
    a tela de espaco em disco mostra.
    """
    monkeypatch.setattr(paths, "congelado", lambda: True)
    raiz = instalacao / paths.PASTA_DADOS

    for d in paths.MAPA:
        assert d.caminho.relative_to(raiz)
    assert paths.arquivo_catalogo().relative_to(raiz)


# --------------------------------------------------------------------------- #
#  A rede de seguranca
# --------------------------------------------------------------------------- #
def test_pasta_de_instalacao_READ_ONLY_cai_no_perfil_em_vez_de_quebrar(
    sem_override, perfil, tmp_path, monkeypatch
):
    """`C:\\Program Files` + UAC: o app tem que continuar abrindo.

    O lugar da instalacao aqui e um ARQUIVO, entao criar `dados/` dentro dele
    levanta `OSError` — o mesmo efeito que a permissao negada, sem depender de
    ACL do Windows nem de rodar como administrador.
    """
    bloqueada = tmp_path / "programa.exe"
    bloqueada.write_bytes(b"")
    monkeypatch.setattr(paths, "raiz_instalacao", lambda: bloqueada)
    monkeypatch.setattr(paths, "congelado", lambda: True)

    assert paths.dados_usuario() == perfil / paths.NOME_APP


def test_a_resposta_da_sondagem_de_escrita_nao_e_medida_toda_vez(
    sem_override, perfil, instalacao, monkeypatch
):
    """`dados_usuario()` e chamada em todo `_sub`; sondar o disco sempre custaria.

    O que NAO pode ser lembrado e a raiz escolhida — trocar `AIDIOBOOK_DADOS`
    tem que valer na hora (e do que a suite inteira depende).
    """
    monkeypatch.setattr(paths, "congelado", lambda: True)
    paths.dados_usuario()

    chamadas = []
    original = paths.Path.write_bytes

    def contando(self, dados):
        chamadas.append(self)
        return original(self, dados)

    monkeypatch.setattr(paths.Path, "write_bytes", contando)
    paths.dados_usuario()
    paths.dados_usuario()

    assert chamadas == []


def test_variavel_de_ambiente_vence_o_modo_portatil(perfil, instalacao, tmp_path, monkeypatch):
    """A saida de emergencia: outro disco, sem mexer em codigo nem em YAML."""
    monkeypatch.setattr(paths, "congelado", lambda: True)
    escolhida = tmp_path / "outro disco" / "aidio"
    monkeypatch.setenv(paths.ENV_DADOS, str(escolhida))

    assert paths.dados_usuario() == escolhida
    assert escolhida.is_dir()


# --------------------------------------------------------------------------- #
#  O que sobra pra tras
# --------------------------------------------------------------------------- #
def test_dado_deixado_no_perfil_deixa_rastro(sem_override, perfil, instalacao, monkeypatch):
    """Ligar o portatil faz o app parecer recem-instalado. Isso nao pode ser mudo.

    Ninguem move nada sozinho (sao gigabytes de PCM); o que nao da e o sintoma
    chegar como "sumiu tudo" em vez de "esta na outra pasta".
    """
    velho = perfil / paths.NOME_APP
    (velho / "config").mkdir(parents=True)
    monkeypatch.setattr(paths, "congelado", lambda: True)

    assert paths.perfil_abandonado() == velho


def test_perfil_vazio_nao_vira_aviso(sem_override, perfil, instalacao, monkeypatch):
    """Instalacao nova nao pode abrir com um aviso sobre dado que nao existe."""
    monkeypatch.setattr(paths, "congelado", lambda: True)
    assert paths.perfil_abandonado() is None


def test_sem_modo_portatil_nao_ha_nada_de_abandonado(sem_override, perfil, instalacao):
    """Usando o perfil, o perfil nao esta abandonado — nao ha o que avisar."""
    (perfil / paths.NOME_APP / "config").mkdir(parents=True)
    assert paths.perfil_abandonado() is None


# --------------------------------------------------------------------------- #
#  A pegadinha do PyInstaller
# --------------------------------------------------------------------------- #
def test_dado_nao_mora_junto_dos_RECURSOS(monkeypatch, tmp_path):
    """`_internal/` e recriada a cada atualizacao — dado dele nao vai la dentro.

    `raiz_recursos()` e `raiz_instalacao()` sao vizinhas e faceis de confundir;
    confundi-las so apareceria como "a atualizacao apagou meus livros", depois
    do M9, na maquina dele.
    """
    exe = tmp_path / "A.Idio Book.exe"
    interno = tmp_path / "_internal"
    interno.mkdir()
    monkeypatch.setattr(paths.sys, "executable", str(exe))
    monkeypatch.setattr(paths.sys, "_MEIPASS", str(interno), raising=False)
    monkeypatch.setattr(paths, "congelado", lambda: True)

    assert paths.raiz_instalacao() == tmp_path
    assert paths.raiz_recursos() == interno
