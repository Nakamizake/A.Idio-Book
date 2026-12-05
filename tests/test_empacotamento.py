"""O M9: o que so quebra no EXECUTAVEL, e as duas regras do instalador.

Este arquivo existe porque o M9 tem uma categoria de defeito propria: coisas
que passam em toda a suite, rodam perfeitamente do fonte, e falham **so** no
programa empacotado — onde nao ha console pra mostrar o erro e nem Python pra
investigar. No primeiro build (2026-09-28) foram tres, e uma delas fazia o
unico executavel que ele usa abrir uma caixa de erro e morrer.

Nao da pra testar aqui o PyInstaller em si (cada build leva minutos e ~1,2 GB).
O que da, e e o que importa, e testar **as condicoes que o empacotamento
cria** — `sys.stdout is None`, `sys.frozen`, nenhum argumento na linha de
comando — e ler o `.iss` pra garantir que as duas promessas feitas a ele
continuam escritas la.
"""

from __future__ import annotations

import logging
import re
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

from aidiobook import cli, logging_setup, paths

ISS = Path(__file__).resolve().parent.parent / "scripts" / "installer.iss"
SPEC = Path(__file__).resolve().parent.parent / "scripts" / "aidiobook.spec"


@contextmanager
def sem_console():
    """A condicao exata do `console=False` do PyInstaller: nao existe saida.

    ## Por que isto NAO pode ser uma fixture — medido em 2026-09-28

    Foi uma primeiro, e os dois testes que dependiam dela passavam **com o
    defeito dentro**. A captura do pytest reinstala `sys.stdout`/`sys.stderr`
    ao entrar na fase de chamada, ou seja DEPOIS dos fixtures: o patch feito
    na preparacao era desfeito antes de a primeira linha do teste rodar. Com
    `-s` (captura desligada) os mesmos testes reprovavam o codigo errado — o
    que provou que nao era o teste que estava certo, era a captura que estava
    no caminho.

    Dentro do corpo, com `with`, o patch vale. E a licao 66 outra vez: o teste
    parecia prender o efeito e prendia o ambiente do pytest.
    """
    antes = (sys.stdout, sys.stderr)
    sys.stdout = None
    sys.stderr = None
    try:
        yield
    finally:
        sys.stdout, sys.stderr = antes


# --------------------------------------------------------------------------- #
#  Sem console
# --------------------------------------------------------------------------- #
def test_o_servidor_SOBE_sem_console(tmp_path, monkeypatch):
    """O defeito que fazia o exe de janela morrer na abertura.

    `uvicorn.Config` monta o `DefaultFormatter` dele, que chama
    `sys.stdout.isatty()` pra decidir se usa cor. Sem console isso e
    `AttributeError` dentro de um `dictConfig`, que vira
    `ValueError: Unable to configure formatter 'default'` — **antes** de o
    servidor existir. Resultado medido no primeiro build do M9: caixa
    "Unhandled exception in script" e o app fechando, toda vez.

    Este teste sobe o servidor de verdade porque o defeito estava justamente
    na construcao do `uvicorn.Config`; um teste com `TestClient` nao passa
    por ela e ficaria verde com o app quebrado.
    """
    from aidiobook.library.catalog import Catalogo
    from aidiobook.player.engine import DispositivoNulo
    from aidiobook.ui.runtime import Runtime
    from aidiobook.ui.server import Servidor

    rt = Runtime(catalogo=Catalogo(":memory:"), dispositivo=DispositivoNulo())
    servidor = Servidor(rt)
    try:
        with sem_console():
            url = servidor.iniciar()
        assert url.startswith("http://127.0.0.1:")
    finally:
        servidor.parar()
        rt.fechar()


def test_log_de_console_nao_e_instalado_quando_nao_ha_console(monkeypatch, tmp_path):
    """Sem isto seria uma excecao levantada e engolida pelo `logging` A CADA
    linha de log, num app que loga o tempo todo. O arquivo continua saindo.
    """
    monkeypatch.setenv(paths.ENV_DADOS, str(tmp_path / "dados"))
    monkeypatch.setattr(logging_setup, "_configurado", False)
    raiz = logging.getLogger()
    antes = list(raiz.handlers)
    try:
        raiz.handlers = []
        with sem_console():
            logging_setup.configurar(console=True)
        fluxos = [h for h in raiz.handlers if isinstance(h, logging.StreamHandler)]
        # `RotatingFileHandler` E um StreamHandler; o que nao pode existir e um
        # que escreva num fluxo inexistente.
        assert all(getattr(h, "stream", None) is not None for h in fluxos)
    finally:
        raiz.handlers = antes
        logging_setup._configurado = True


# --------------------------------------------------------------------------- #
#  Duplo clique
# --------------------------------------------------------------------------- #
def test_duplo_clique_no_icone_abre_a_UI(monkeypatch):
    """Congelado e sem argumento = ele clicou no icone.

    Imprimir a ajuda do `argparse` num executavel de janela nao mostra nada a
    ninguem: o programa abriria e fecharia na cara dele — e clicar no icone e
    o unico jeito que ele tem de usar isto.
    """
    chamou = []
    monkeypatch.setattr(paths, "congelado", lambda: True)
    monkeypatch.setattr(cli, "_cmd_ui", lambda args: chamou.append(args) or 0)

    assert cli.main([]) == 0
    assert chamou, "duplo clique nao abriu a UI"


def test_do_FONTE_sem_argumento_continua_mostrando_a_ajuda(monkeypatch, capsys):
    """O contrapeso: no terminal, `python main.py` sem nada tem que ensinar."""
    monkeypatch.setattr(paths, "congelado", lambda: False)
    assert cli.main([]) == 0
    assert "comando" in capsys.readouterr().out


# --------------------------------------------------------------------------- #
#  As duas promessas escritas no instalador
# --------------------------------------------------------------------------- #
def test_o_instalador_NAO_propoe_program_files():
    """Os dados moram em `{app}\\dados`, e sob UAC nao se escreve em
    `C:\\Program Files` — a instalacao cairia na rede de seguranca no primeiro
    boot e a decisao dele ("nao usar nada do appdata") nao valeria nada.
    """
    texto = ISS.read_text(encoding="utf-8")
    assert "PrivilegesRequired=lowest" in texto
    assert "DefaultDirName={localappdata}\\Programs\\" in texto
    assert "{pf}" not in texto and "{commonpf" not in texto


def test_o_instalador_AVISA_pasta_fora_do_perfil():
    """Auditoria de 2026-12-05: fora do perfil, outra conta do Windows pode
    mexer em `{app}\\dados` (incluindo a lista de celulares). Aviso na pagina
    de pasta, que pergunta e deixa seguir — nao bloqueio."""
    texto = ISS.read_text(encoding="utf-8")
    assert "function NextButtonClick" in texto
    assert "CurPageID = wpSelectDir" in texto and "DentroDoPerfil(WizardDirValue())" in texto
    assert "GetEnv('USERPROFILE')" in texto
    # Silencioso (/SILENT) responde "sim": atualizacao automatica nao trava.
    assert "MB_YESNO, IDYES) = IDYES" in texto


def test_nem_o_instalador_nem_o_desinstalador_apagam_a_pasta_do_app():
    """A regra que protege o que nao volta.

    Com os dados dentro de `{app}`, um `Type: filesandordirs` em `{app}` levaria
    junto o catalogo, o progresso e os MP3 que ele mandou GUARDAR. O Inno remove
    so o que instalou; o perigo e alguem acrescentar essa linha depois "pra
    limpar direito" — no `[UninstallDelete]` (ao desinstalar) ou no
    `[InstallDelete]` (a cada ATUALIZACAO, que agora e rodar o instalador por
    cima: seria pior ainda).
    """
    # Sem os comentarios: o proprio .iss EXPLICA a regra citando a diretiva
    # proibida, e o primeiro teste que escrevi reprovou o arquivo pela prosa
    # dele. O que se quer prender e a diretiva, nao a palavra.
    diretivas = [
        ln for ln in ISS.read_text(encoding="utf-8").lower().splitlines()
        if not ln.lstrip().startswith(";")
    ]
    assert not any("filesandordirs" in ln for ln in diretivas), (
        "alguem pos uma remocao ampla no .iss — isso apaga os MP3 guardados"
    )

    # As duas secoes so podem apagar arquivo NOMEADO, e nunca nada sob dados.
    # Hoje e uma linha so: o `versao.txt` que o patch (removido em 2026-10-30)
    # deixou nas instalacoes 1.x. `Type: files` com nome exato nao varre pasta;
    # se alguem trocar por `dirifempty` ou por um curinga, isto reprova.
    dentro = False
    for ln in diretivas:
        if ln.strip().startswith("["):
            dentro = ln.strip() in ("[uninstalldelete]", "[installdelete]")
            continue
        if not dentro or not ln.strip():
            continue
        assert "type: files;" in ln, f"remocao no .iss so aceita `Type: files`: {ln.strip()}"
        assert "*" not in ln and "?" not in ln, f"curinga numa remocao do .iss: {ln.strip()}"
        assert "dados" not in ln, f"isto apaga dado do usuario: {ln.strip()}"


# --------------------------------------------------------------------------- #
#  O tamanho do instalador
# --------------------------------------------------------------------------- #
def _modelos():
    sys.path.insert(0, str(ISS.parent))
    from modelos_catalogo import modelos_necessarios

    return modelos_necessarios(ISS.parent.parent)


# As 7 vozes que ELE reprovou de ouvido no M1 (`saida/bakeoff/` guarda o
# julgamento no nome dos .wav). Nenhuma pode voltar ao instalador por descuido.
REPROVADAS = (
    "pt_BR-faber-medium",
    "pt_BR-edresson-low",
    "pt_BR-cadu-medium",
    "pt_BR-jeff-medium",
    "en_US-amy-medium",
    "en_US-lessac-high",
    "en_US-ryan-high",
)


@pytest.mark.parametrize("voz", REPROVADAS)
def test_voz_REPROVADA_no_bakeoff_nao_viaja_no_instalador(voz):
    """O instalador levava 524,6 MB de voz que a UI nem oferece (2026-10-02).

    O `catalogo` do `voice.yaml` existe pra que voz ruim nao chegue ao seletor
    — "a restricao nº 6 so vale alguma coisa se algo impedir a voz ruim de
    aparecer". Mandar o arquivo dela mesmo assim nao e so desperdicio: e a
    mesma lista de vozes existindo em dois lugares, que foi o que me fez
    mandar a pasta inteira em primeiro lugar.
    """
    nomes = {m.name for m in _modelos()}
    assert f"{voz}.onnx" not in nomes


def test_as_vozes_do_catalogo_viajam():
    """O contrapeso, pra "nao mandar nada" nao passar por economia.

    O Kokoro e um arquivo com todas as vozes dentro, entao as 6 vozes Kokoro
    do catalogo sao o mesmo par de arquivos; a Piper aprovada e um `.onnx`
    proprio.
    """
    nomes = {m.name for m in _modelos()}
    assert "kokoro-v1.0.onnx" in nomes
    assert "voices-v1.0.bin" in nomes
    assert "en_US-hfc_female-medium.onnx" in nomes


def test_voz_no_catalogo_SEM_o_arquivo_derruba_o_build(tmp_path):
    """Falhar ao empacotar e muito melhor do que falhar na mao dele.

    Um instalador sem o modelo de uma voz do catalogo nao da erro nenhum —
    ate ele escolher aquela voz, semanas depois, sem ninguem por perto.
    """
    sys.path.insert(0, str(ISS.parent))
    from modelos_catalogo import modelos_necessarios

    (tmp_path / "config").mkdir()
    # `por_idioma`, como no arquivo real. A primeira versao deste teste escrevia
    # `pt:` no topo — a mesma chave errada que o codigo lia —, entao passava
    # verde com os dois errados juntos. Teste e codigo lendo a mesma chave
    # errada nao prende nada (licao 100).
    (tmp_path / "config" / "voice.yaml").write_text(
        "por_idioma:\n  pt:\n    engine: piper\n    voz: pt_BR-inexistente\n",
        encoding="utf-8",
    )
    with pytest.raises(FileNotFoundError, match="get_voices"):
        modelos_necessarios(tmp_path)


def test_o_spec_traz_o_que_so_quebra_no_exe():
    """As tres armadilhas medidas deste stack, cada uma com seu motivo.

    Nao e teste de estilo: cada nome aqui saiu de um build que falhou.
    `espeakng_loader` e o classico (o app abre e nao fala), `language_tags`
    derrubou a primeira sintese, e o `_normalizar_msvc` conserta o runtime da
    Microsoft que o PyInstaller pega do `PATH` da maquina de quem compila.
    """
    texto = SPEC.read_text(encoding="utf-8")
    for peca in ("espeakng_loader", "onnxruntime", "lingua", "language_tags"):
        assert peca in texto, f"o .spec deixou de coletar {peca}"
    assert "_normalizar_msvc" in texto
    # One-dir: one-file descompactaria ~920 MB de modelo a cada abertura.
    assert "COLLECT(" in texto


# --------------------------------------------------------------------------- #
#  A poda dos dados de idioma
# --------------------------------------------------------------------------- #
PT_E_EN = """por_idioma:
  pt: {engine: kokoro, voz: pm_santa}
  en: {engine: kokoro, voz: af_heart}
catalogo:
  pt: [{engine: kokoro, voz: pm_santa}]
  en: [{engine: kokoro, voz: af_heart}]
"""


def _raiz_com(tmp_path: Path, yaml_voz: str) -> Path:
    (tmp_path / "config").mkdir(exist_ok=True)
    (tmp_path / "config" / "voice.yaml").write_text(yaml_voz, encoding="utf-8")
    return tmp_path


def _podar(tmp_path, destinos, yaml_voz=PT_E_EN):
    """Poda `destinos`, devolvendo os que ficaram (de volta com `/`).

    Os caminhos chegam aqui com `/` e vao pro TOC com a barra do Windows, que
    e como o PyInstaller monta: assim o teste cobre a normalizacao tambem.
    """
    sys.path.insert(0, str(ISS.parent))
    from poda_dados import podar

    sep = chr(92)
    datas = [(d.replace("/", sep), "/nao/existe", "DATA") for d in destinos]
    ficam, _ = podar(datas, _raiz_com(tmp_path, yaml_voz))
    return [d.replace(sep, "/") for d, _, _ in ficam]


def test_dados_de_idioma_que_o_app_NAO_fala_nao_viajam(tmp_path):
    """17,4 MB do one-dir de 719 eram russo, chines e mais 110 linguas.

    O `ru_dict` do espeak sozinho tem 8,1 MB. Nenhum desses idiomas pode ser
    escolhido: quem decide o que o app fala e o `catalogo` do voice.yaml.
    """
    falados = [
        "espeakng_loader/espeak-ng-data/pt_dict",
        "espeakng_loader/espeak-ng-data/en_dict",
    ]
    ficam = _podar(
        tmp_path,
        [
            "babel/locale-data/ru.dat",
            "babel/locale-data/ja.dat",
            "espeakng_loader/espeak-ng-data/ru_dict",
            "espeakng_loader/espeak-ng-data/cmn_dict",
            "onnxruntime/transformers/benchmark.py",
            "onnxruntime/quantization/quantize.py",
            *falados,
        ],
    )
    assert ficam == falados, f"a poda errou o alvo: ficou {ficam}"


def test_o_que_FAZ_FALAR_fica(tmp_path):
    """O contrapeso, e o unico que importa de verdade.

    Cada caminho aqui ja derrubou um build ou derrubaria a sintese: as tabelas
    compartilhadas do espeak (`phondata` e companhia valem pra TODO idioma e
    nao dao pra fatiar por lingua), o `capi/` que carrega a sessao do ONNX, a
    tabela IANA do `language_tags` (que derrubou a primeira sintese do M9) e
    os modelos de voz.
    """
    destinos = [
        "babel/locale-data/root.dat",
        "babel/locale-data/pt_BR.dat",
        "babel/locale-data/en_US.dat",
        "babel/global.dat",
        "espeakng_loader/espeak-ng-data/pt_dict",
        "espeakng_loader/espeak-ng-data/en_dict",
        "espeakng_loader/espeak-ng-data/phondata",
        "espeakng_loader/espeak-ng-data/phontab",
        "espeakng_loader/espeak-ng-data/intonations",
        "espeakng_loader/espeak-ng-data/voices/!v/adam",
        "espeakng_loader/espeak-ng-data/lang/roa/pt",
        "onnxruntime/capi/onnxruntime_inference_collection.py",
        "language_tags/data/json/index.json",
        "models/tts/kokoro-v1.0.onnx",
        "config/voice.yaml",
    ]
    assert _podar(tmp_path, destinos) == destinos


def test_idioma_NOVO_no_catalogo_passa_a_preservar_os_dados_dele(tmp_path):
    """A licao 97 aplicada a poda: a lista de idiomas sai do voice.yaml.

    Se estivesse escrita dentro do `poda_dados.py`, acrescentar espanhol ao
    catalogo daria um app que fala espanhol **sem dicionario** — e isso nao
    quebra build nenhum, so estraga a pronuncia, no ouvido dele, semanas
    depois.
    """
    com_es = PT_E_EN + "  es: [{engine: kokoro, voz: ef_dora}]\n"
    # Os dois falados entram no TOC porque o TOC de verdade sempre os tem: a
    # guarda do `poda_dados` levanta se um idioma do catalogo nao tiver
    # dicionario, e e ela que cobre o caso do codigo divergente (`zh`/`cmn`).
    base = [
        "espeakng_loader/espeak-ng-data/pt_dict",
        "espeakng_loader/espeak-ng-data/en_dict",
    ]
    so_do_es = [
        "espeakng_loader/espeak-ng-data/es_dict",
        "babel/locale-data/es_MX.dat",
    ]
    assert _podar(tmp_path, base + so_do_es, com_es) == base + so_do_es
    assert _podar(tmp_path, base + so_do_es) == base, (
        "sem `es` no catalogo, es_dict e es_MX.dat sao peso morto"
    )


def test_idioma_SEM_dicionario_no_espeak_derruba_o_build(tmp_path):
    """Mesma regra do `modelos_catalogo`: falhar ao empacotar, nao na mao dele."""
    sys.path.insert(0, str(ISS.parent))
    from poda_dados import podar

    raiz = _raiz_com(tmp_path, PT_E_EN + "  tlh: [{engine: kokoro, voz: klingon}]\n")
    datas = [("espeakng_loader/espeak-ng-data/pt_dict", "/nao/existe", "DATA")]
    with pytest.raises(FileNotFoundError, match="APELIDOS_ESPEAK"):
        podar(datas, raiz)


def test_padrao_de_por_idioma_FORA_do_catalogo_ainda_viaja(tmp_path):
    """A rede de seguranca que ficou um dia desligada (licao 100).

    Ela lia `cfg["pt"]` e a chave do arquivo e `por_idioma`: os padroes nunca
    entraram. Inofensivo hoje porque os dois padroes tambem estao no catalogo
    — e um padrao fora do catalogo geraria um instalador que nao abre livro
    NENHUM, que e a pior falha possivel na maquina dele.
    """
    sys.path.insert(0, str(ISS.parent))
    from modelos_catalogo import modelos_necessarios

    raiz = _raiz_com(
        tmp_path,
        "por_idioma:\n  pt: {engine: piper, voz: so-no-padrao}\n"
        "catalogo:\n  en: [{engine: piper, voz: no-catalogo}]\n"
        "piper: {pasta_modelos: models/tts}\n",
    )
    modelos = raiz / "models" / "tts"
    modelos.mkdir(parents=True)
    for voz in ("so-no-padrao", "no-catalogo"):
        (modelos / f"{voz}.onnx").write_bytes(b"x")
        (modelos / f"{voz}.onnx.json").write_text("{}", encoding="utf-8")

    nomes = {m.name for m in modelos_necessarios(raiz)}
    assert "so-no-padrao.onnx" in nomes, "o padrao de `por_idioma` nao foi embarcado"


def test_o_spec_PODA(tmp_path):
    """Pro modulo nao ficar escrito e desligado — que foi o defeito da vez."""
    texto = SPEC.read_text(encoding="utf-8")
    assert "from poda_dados import podar" in texto
    assert "a.datas, _relatorio = podar(a.datas, RAIZ)" in texto

# --------------------------------------------------------------------------- #
#  Os scripts de build
# --------------------------------------------------------------------------- #
def test_script_ps1_com_acento_tem_BOM():
    """Sem BOM, o PowerShell 5.1 pode nao rodar UMA LINHA do script.

    Ele le .ps1 sem BOM na codepage ANSI do sistema. Um travessao vira
    `â€”`, e o 0x94 dessa sequencia e a ASPA tipografica de fechamento — se
    isso cai DENTRO DE UM LITERAL DE STRING, o parser ve fim de string ali e
    o arquivo inteiro morre com `ParserError`, antes da primeira instrucao.

    ## O que foi medido, e onde eu tinha exagerado

    Experimento (2026-10-02), `.ps1` sem BOM, travessao real:
    - dentro de string (`throw ("... — ...")`) -> **ParserError**, nao executa;
    - so em comentario (`# ... — ...`)          -> **executa normalmente**.

    Entao a quebra e condicional. O caso real foi o `build.ps1`: a verificacao
    de precondicao escrita no fim do M9 tinha um travessao na **mensagem de
    erro** (literal de string) e por isso o script **nasceu morto** — nunca
    rodou uma linha, embora eu tivesse anotado a verificacao como pronta.
    O `get_voices.ps1` sempre funcionou por ser ASCII puro. E o `get_ocr.ps1`
    **NAO estava quebrado**: o unico byte nao-ASCII dele e um emoji em
    comentario. Eu afirmei que estava, e que isso explicava o "nao funcionou"
    que ele relatou; estava errado — aquilo foi o 403 do servidor, como ele
    mesmo disse.

    ## Por que a regra e mais larga que o defeito

    De proposito. "ASCII ou BOM" previne a classe inteira sem obrigar ninguem
    a raciocinar, a cada edicao, se o caractere caiu em comentario ou em
    string. Mover uma frase de um comentario pra uma mensagem de erro nao
    pode ser o momento em que o script para de funcionar.

    Nota sobre verificacao: `[Parser]::ParseFile` **nao serve** de oraculo
    aqui — a API le como UTF-8 e aprova arquivo que falha ao executar. O
    oraculo valido e executar o script.
    """
    scripts = sorted((ISS.parent).glob("*.ps1"))
    assert scripts, "nenhum .ps1 encontrado — o teste perdeu o alvo"
    for script in scripts:
        bruto = script.read_bytes()
        if all(b < 128 for b in bruto):
            continue
        assert bruto[:3] == b"\xef\xbb\xbf", (
            f"{script.name} tem byte nao-ASCII e NAO tem BOM: o PowerShell 5.1 "
            "vai falhar no parser antes de executar qualquer coisa"
        )

# --------------------------------------------------------------------------- #
#  O pacote nao pode saber falar com a internet
# --------------------------------------------------------------------------- #
def _toc(*modulos):
    """Um TOC do PyInstaller de brincadeira: (nome, caminho, tipo)."""
    return [(m, f"/falso/{m}.pyc", "PYMODULE") for m in modulos]


def test_cliente_http_no_pacote_DERRUBA_o_build():
    """O defeito que a auditoria achou (2026-10-02): 65 modulos de httpx.

    O `requirements.txt` afirmava que nada daquilo entrava no instalador. O
    caminho era `rdflib/contrib/rdf4j/client.py`, que tem `import httpx` no
    topo; o `rdflib/__init__.py` nao importa `contrib`, mas o PyInstaller varre
    submodulos — e resolveu **so porque o httpx estava no venv por causa dos
    testes**. Num app offline por restricao, isso embarca a capacidade de sair:
    cliente TLS com proxy, SOCKS e lista de CAs pronta.

    Tem que ser o BUILD que falha. A presenca do httpx nao muda nada no
    comportamento do app, entao nenhum teste de funcionalidade pegaria a volta
    dele — foi assim que ficou um marco inteiro no pacote.
    """
    import sys

    sys.path.insert(0, str(ISS.parent))
    from nada_de_rede import exigir_pacote_sem_rede

    with pytest.raises(SystemExit, match="httpx"):
        exigir_pacote_sem_rede(_toc("aidiobook.cli", "httpx._client", "numpy"))


def test_h11_e_bottle_NAO_podem_ser_barrados():
    """O contrapeso que vale mais que o teste de cima.

    A auditoria sugeriu excluir `h11` junto com o httpx. Isso **mataria o
    app**: o `httptools` nao esta instalado, entao o uvicorn usa o `h11` pra
    falar HTTP/1.1 e e ele que serve a UI em 127.0.0.1
    (`uvicorn.protocols.http.h11_impl` esta no pacote). E o `bottle` entra pelo
    `webview/http.py`, que o `webview/__init__.py` importa ao avaliar
    `http.BottleServer` como valor PADRAO de argumento — sem ele a janela nao
    abre.

    Os dois quebrariam **so no exe**, que e a pior categoria de defeito deste
    projeto. A distincao e simples: `httpx` fala com a internet, `h11` e
    `bottle` falam com o localhost.
    """
    import sys

    sys.path.insert(0, str(ISS.parent))
    from nada_de_rede import conferir

    assert conferir(_toc("h11", "h11._connection", "bottle")) == []

    texto = SPEC.read_text(encoding="utf-8")
    excluidos = texto.split("excludes=[", 1)[1].split("]", 1)[0]
    for preciso in ('"h11"', '"bottle"', '"uvicorn"', '"webview"'):
        assert preciso not in excluidos, (
            f"{preciso} entrou nos excludes do .spec — isso quebra o app so no exe"
        )


def test_o_spec_exclui_o_subarvore_do_httpx_e_LIGA_a_trava():
    """Modulo escrito e desligado foi o defeito da vez (duas vezes hoje)."""
    texto = SPEC.read_text(encoding="utf-8")
    excluidos = texto.split("excludes=[", 1)[1].split("]", 1)[0]
    for fora in ("rdflib.contrib", "httpx", "httpcore", "certifi", "starlette.testclient"):
        assert f'"{fora}"' in excluidos, f"o .spec deixou de excluir {fora}"

    # Sem os comentarios: a primeira versao deste teste aceitava a chamada
    # COMENTADA (`pass  # exigir_pacote_sem_rede(...)`) e passava verde com a
    # trava desligada. E o mesmo defeito do teste do .iss — procurar a palavra
    # em vez de procurar o CODIGO.
    executaveis = [
        ln for ln in texto.splitlines() if not ln.lstrip().startswith("#")
    ]
    chamadas = [ln for ln in executaveis if "exigir_pacote_sem_rede(a.pure" in ln]
    assert chamadas, "a trava anti-rede nao e CHAMADA no .spec (comentario nao conta)"
    assert not any("#" in ln.split("exigir_pacote_sem_rede")[0] for ln in chamadas), (
        "a chamada da trava esta comentada"
    )


# O UNICO arquivo do app que pode falar com a internet (1.5.0, decisao dele):
# a verificacao de atualizacoes, opt-in e desligada por padrao.
SAIDA_PERMITIDA = "atualizacao.py"


def test_o_app_nao_tem_codigo_de_rede_de_saida():
    """A restricao nº 1 lida no FONTE, nao no pacote.

    O pacote e verificado no build; isto verifica o que escrevemos. Desde a
    1.5.0 ha UMA excecao, nomeada: `aidiobook/atualizacao.py`, e so com
    `http.client` (biblioteca padrao). Qualquer outro arquivo, ou outro
    cliente HTTP ali, reprova.
    """
    raiz = Path(__file__).resolve().parent.parent / "aidiobook"
    proibidos = ("import requests", "import httpx", "import aiohttp",
                 "urllib.request", "urlopen", "http.client", "smtplib")
    achados = []
    for py in raiz.rglob("*.py"):
        texto = py.read_text(encoding="utf-8")
        for termo in proibidos:
            if termo == "http.client" and py.relative_to(raiz).as_posix() == SAIDA_PERMITIDA:
                continue
            if termo in texto:
                achados.append(f"{py.relative_to(raiz)}: {termo}")
    assert not achados, "codigo de rede de saida no app offline: " + "; ".join(achados)


def test_a_unica_saida_fala_so_com_o_github_e_so_quando_ligada():
    """O que a excecao acima pode fazer, preso em teste: um host fixo, nenhum
    host vindo de variavel, e a consulta recusada com a opcao desligada."""
    from aidiobook import atualizacao

    texto = (Path(__file__).resolve().parent.parent / "aidiobook" / SAIDA_PERMITIDA).read_text(
        encoding="utf-8"
    )
    assert atualizacao.HOST == "api.github.com"
    assert texto.count("HTTPSConnection(") == 1 and "HTTPSConnection(HOST," in texto
    assert "HTTPConnection(" not in texto  # sem HTTP puro
    assert "webbrowser.open(url)" in texto and "pagina_da_versao" in texto

# --------------------------------------------------------------------------- #
#  Versao unica, e atualizar e rodar o instalador por cima
# --------------------------------------------------------------------------- #
def _define(texto: str, nome: str) -> str:
    """O valor de um `#define X "valor"` do .iss (o ultimo, que e o que vale)."""
    achados = re.findall(rf'#define\s+{nome}\s+"([^"]+)"', texto)
    assert achados, f"nao achei #define {nome}"
    return achados[-1]


def test_a_versao_do_iss_concorda_com_a_do_pacote():
    """Elas discordaram por meses: o .iss dizia 1.0.0 e o pacote 0.1.0.

    Ninguem notou porque nenhuma das duas errava sozinha o bastante. A versao e
    o que aparece em "Aplicativos instalados" e no nome do instalador que ele
    roda por cima pra atualizar; duas verdades ali sao duas respostas pra "qual
    versao eu tenho?".
    """
    from aidiobook import __version__

    assert _define(ISS.read_text(encoding="utf-8"), "Versao") == __version__


def test_o_instalador_da_versao_nova_ATUALIZA_a_instalacao_existente():
    """Sem patch desde 2026-10-30 (decisao dele: um patch serve so pra UMA
    versao de origem). Atualizar e rodar o instalador completo por cima, e isso
    depende de tres linhas do .iss que parecem configuracao qualquer:

    - o `AppId` fixo: trocado, o Windows ve um programa NOVO e instala do lado,
      com uma `dados\\` vazia — ele abre o app e a biblioteca sumiu;
    - a pasta anterior proposta de novo (`UsePreviousAppDir`, ligado por
      padrao no Inno): desligado, a pagina de pasta volta pro padrao e quem
      instalou noutro disco atualiza no lugar errado;
    - `CloseApplications`: sem ele, o app aberto segura os arquivos e o Inno
      pede reinicio no meio da atualizacao.
    """
    texto = ISS.read_text(encoding="utf-8")
    assert "AppId={{7C4E1E8A-7B3D-4F1A-9E2C-A1D05B4F8E31}" in texto, "o AppId mudou"
    assert "UsePreviousAppDir=no" not in texto
    assert "CloseApplications=yes" in texto
