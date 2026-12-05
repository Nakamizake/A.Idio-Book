"""Todos os caminhos do A.Idio Book vivem aqui — e SO aqui.

Duas separacoes importam:

1. **Recurso vs. dado do usuario.** Recurso (modelo de voz, config de exemplo,
   arquivos da UI) e read-only e viaja junto do programa; dado do usuario
   (catalogo, cache de audio, progresso de leitura, log) e read-write.

2. **Rodando do fonte vs. congelado pelo PyInstaller.** So este modulo olha
   `sys.frozen` / `sys._MEIPASS`. O resto do codigo chama `recurso(...)` e nao
   sabe a diferenca.

## Onde os dados moram: PORTATIL por padrao (decidido com ele, 2026-09-27)

> "eu queria centralizar tudo do app por default na pasta de instalacao dele,
> ou seja, nao usar nada do appdata. Isso pq eu sei q o usuario n gosta de apps
> q saem se espalhando por ai."

Entao o padrao virou **`<pasta do programa>\\dados\\`**: instalacao e dados no
mesmo lugar, um diretorio so pra ele olhar, copiar ou apagar. `%LOCALAPPDATA%`
deixa de ser o destino e vira **rede de seguranca**.

Ela continua existindo porque o motivo original nao sumiu: **escrever no
diretorio de instalacao e impossivel sob UAC** (`C:\\Program Files`). O
programa nao pode simplesmente quebrar ali, entao a escolha e feita por
MEDICAO e nao por suposicao — `_escrevivel()` tenta criar um arquivo de
verdade, e so cai pro `%LOCALAPPDATA%` quando nao consegue. Duas consequencias
que nao dao pra esquecer:

- **O instalador do M9 tem que instalar fora do Program Files** (o padrao
  passa a ser `%LOCALAPPDATA%\\Programs\\A.Idio Book`), senao o modo portatil
  cai na rede de seguranca no primeiro boot e a promessa acima nao vale.
- **O desinstalador NAO pode apagar `{app}` inteiro.** Com os dados la dentro,
  desinstalar levaria junto o que ele mandou guardar. `dados\\` fica fora do
  `Type: filesandordirs` do .iss, e isso e requisito, nao capricho.

A ordem de decisao, de fora pra dentro:

1. `AIDIOBOOK_DADOS` no ambiente — vence tudo. E o que a suite usa pra nunca
   escrever nem no repo nem no `%LOCALAPPDATA%` de quem roda os testes.
2. **Modo portatil**: `<pasta do programa>\\dados`, se der pra escrever la.
   Ligado por padrao no executavel congelado; rodando do fonte, so com o
   arquivo-marca `portatil.txt` na raiz (senao a suite e o dev encheriam o
   proprio repo de PCM, e a instalacao de desenvolvimento de quem ja tem
   742 MB de cache mudaria de lugar sem avisar).
3. `%LOCALAPPDATA%\\A.Idio Book` (ou XDG no Linux).

Restricao nº 5 do projeto: o codigo e OS-agnostico (so o instalador e Windows).
Por isso `dados_usuario()` tem ramo XDG — no Linux o app roda do fonte.
"""

from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

NOME_APP = "A.Idio Book"

# Raiz do projeto = pasta acima de aidiobook/ (mesma convencao da LucyChan).
RAIZ_FONTE = Path(__file__).resolve().parent.parent

# Variavel de ambiente que vence tudo. Existe pra suite e pra ele poder apontar
# os dados pra outro disco sem mexer em codigo nem em YAML.
ENV_DADOS = "AIDIOBOOK_DADOS"

# Rodando do fonte, este arquivo na raiz liga o modo portatil. E o jeito de ele
# testar aqui, antes do instalador, o mesmo comportamento que a maquina dele vai
# ter — sem isso o modo portatil so existiria depois do M9.
MARCA_PORTATIL = "portatil.txt"

# Subpasta dos dados dentro da pasta do programa. Nome curto e obvio de
# proposito: ele vai olhar isto no Explorer.
PASTA_DADOS = "dados"


def congelado() -> bool:
    """True quando rodando dentro do executavel do PyInstaller (M9)."""
    return getattr(sys, "frozen", False)


def raiz_recursos() -> Path:
    """Onde ficam os arquivos que viajam junto do programa (read-only).

    No PyInstaller one-dir, `sys._MEIPASS` e a pasta `_internal` ao lado do
    .exe — e la que caem os modelos e a UI declarados no .spec.
    """
    if congelado():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return RAIZ_FONTE


def raiz_instalacao() -> Path:
    """A pasta do PROGRAMA — onde o .exe esta, nao onde os recursos estao.

    Nao e a mesma coisa que `raiz_recursos()`: no PyInstaller one-dir os
    recursos ficam em `_internal\\`, que o instalador recria a cada
    atualizacao. Dado do usuario nao pode morar la dentro.
    """
    if congelado():
        return Path(sys.executable).resolve().parent
    return RAIZ_FONTE


def recurso(caminho: str | Path) -> Path:
    """Resolve um caminho de recurso relativo (ex.: 'models/tts/kokoro-v1.0.onnx').

    Caminho absoluto passa reto — o usuario pode apontar um modelo fora da
    instalacao pelo YAML sem que nada aqui atrapalhe.
    """
    p = Path(caminho)
    return p if p.is_absolute() else raiz_recursos() / p


def modo_portatil() -> bool:
    """Os dados devem ficar junto do programa?

    Congelado: sim, e o padrao. Do fonte: so com o `portatil.txt` na raiz.
    """
    return congelado() or (raiz_instalacao() / MARCA_PORTATIL).exists()


# A sondagem de escrita cria e apaga um arquivo; `dados_usuario()` e chamada
# muitas vezes por segundo (todo `_sub`). O resultado e lembrado POR CAMINHO —
# nao a raiz resolvida —, entao trocar `AIDIOBOOK_DADOS` no meio da suite
# continua valendo na hora, que e do que os testes dependem.
_ESCREVIVEL: dict[Path, bool] = {}


def _escrevivel(raiz: Path) -> bool:
    """Da pra gravar em `raiz`? Descobre GRAVANDO, nao perguntando.

    `os.access` mente no Windows (ignora ACL e virtualizacao), e um `is_dir()`
    verdadeiro num `Program Files` protegido nao diz nada sobre escrita. O
    unico teste honesto e escrever.
    """
    lembrado = _ESCREVIVEL.get(raiz)
    if lembrado is not None:
        return lembrado
    try:
        raiz.mkdir(parents=True, exist_ok=True)
        alvo = raiz / ".escrita"
        alvo.write_bytes(b"")
        alvo.unlink()
        ok = True
    except OSError as e:
        log.warning("nao da pra gravar em %s (%s) — os dados vao pro perfil do usuario", raiz, e)
        ok = False
    _ESCREVIVEL[raiz] = ok
    return ok


def _no_perfil() -> Path:
    """A rede de seguranca: `%LOCALAPPDATA%\\A.Idio Book` (XDG no Linux).

    LOCALAPPDATA (nao APPDATA) porque cache de audio e catalogo nao devem
    viajar em perfil roaming corporativo.
    """
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return base / NOME_APP
    base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "aidiobook"


def dados_usuario() -> Path:
    """Diretorio read-write dos dados dele. Criado sob demanda.

    Por padrao `<pasta do programa>\\dados` — ver o cabecalho do modulo para a
    ordem de decisao completa e para o porque de a rede de seguranca existir.
    """
    escolhido = os.environ.get(ENV_DADOS)
    if escolhido:
        raiz = Path(escolhido).expanduser()
    elif modo_portatil() and _escrevivel(raiz_instalacao() / PASTA_DADOS):
        raiz = raiz_instalacao() / PASTA_DADOS
    else:
        raiz = _no_perfil()

    raiz.mkdir(parents=True, exist_ok=True)
    return raiz


def perfil_abandonado() -> Path | None:
    """Sobrou dado no `%LOCALAPPDATA%` depois que o modo portatil ligou?

    Ligar o modo portatil numa instalacao que ja rodava faz o app parecer
    recem-instalado: catalogo vazio, nenhuma pronuncia, nenhum MP3 guardado —
    tudo intacto, so que na pasta de antes. Ninguem mexe em nada aqui (mover
    gigabytes de PCM sozinho, na primeira abertura, e a ultima coisa que este
    programa deveria fazer), mas fica **registrado**: sem esta linha o sintoma
    chega como "sumiu tudo" e nao como "esta na outra pasta".
    """
    antigo = _no_perfil()
    if dados_usuario() == antigo:
        return None
    try:
        return antigo if antigo.is_dir() and any(antigo.iterdir()) else None
    except OSError:
        return None


def _sub(nome: str) -> Path:
    p = dados_usuario() / nome
    p.mkdir(parents=True, exist_ok=True)
    return p


def dir_cache_audio() -> Path:
    """Shards PCM sintetizados. Descartavel: apagar so custa re-sintetizar."""
    return _sub("cache/audio")


def dir_cache_parse() -> Path:
    """Texto extraido e limpo dos livros.

    ATENCAO: para livro OCRado esta e a UNICA copia do texto (o PDF nao tem
    camada de texto e refazer o OCR custa horas). Limpar este cache NAO e
    operacao inocente — ver §5 do PLANO.md.
    """
    return _sub("cache/parse")


def dir_logs() -> Path:
    return _sub("logs")


def dir_export() -> Path:
    """Destino default do export de MP3 (o usuario pode escolher outro)."""
    return _sub("export")


def arquivo_catalogo() -> Path:
    """SQLite com a biblioteca escaneada + classificacao + progresso."""
    return dados_usuario() / "catalogo.db"


def dir_config_usuario() -> Path:
    """YAMLs editados por ele pela UI, sobrepondo os de `config/` do programa."""
    return _sub("config")


def dir_conexao() -> Path:
    """Certificado do PC e celulares pareados ("Conectar celular", 1.4.0).

    A chave privada mora aqui. Nao e descartavel por um motivo pratico: apagar
    troca a impressao digital do PC, e todo celular pareado passa a recusar a
    conexao (de proposito — e o que o pino do certificado existe pra fazer).
    """
    return _sub("conexao")


def dir_modulos() -> Path:
    """Modulos opcionais instalados a parte — hoje so `ocr/` (M8).

    `ingest/registry.py` descobre a capacidade de OCR pela PRESENCA de
    `modulos/ocr/`: instalar o modulo liga o recurso sem ele configurar nada.
    Fica ao lado do programa (o instalador do OCR escreve ali), nao nos dados.
    """
    return raiz_recursos() / "modules"


def ocr_disponivel() -> bool:
    """Ha modulo de OCR instalado? (nao carrega nada — so olha o disco)"""
    return (dir_modulos() / "ocr").is_dir()


# --------------------------------------------------------------------------- #
#  O mapa, pra ele PODER OLHAR
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Diretorio:
    """Uma pasta nossa, descrita pra quem nao le codigo.

    Existe porque "o programa nao sai espalhando arquivo pelo PC" era, ate
    aqui, uma promessa que so o codigo sabia cumprir. A tela de espaco em disco
    le esta lista; o `abrir_pasta` da UI so aceita uma `chave` daqui, e nunca um
    caminho — e o que impede o botao "abrir a pasta" de virar "abra qualquer
    lugar do disco" (mesmo cuidado do endpoint de MP3, item 27 do CLAUDE.md).
    """

    chave: str
    titulo: str
    explicacao: str
    # Da pra apagar sem perder nada insubstituivel? Isto manda no botao
    # "limpar" da UI, entao errar aqui e apagar o que nao volta.
    descartavel: bool

    @property
    def caminho(self) -> Path:
        return _POR_CHAVE[self.chave]()


MAPA: tuple[Diretorio, ...] = (
    Diretorio(
        "cache_audio",
        "Áudio já narrado",
        "O MP3 e os dados de cada capítulo que ele já ouviu. É o que ocupa "
        "espaço de verdade, e o que o limite de tamanho controla. Apagar só "
        "custa o programa narrar de novo.",
        descartavel=True,
    ),
    Diretorio(
        "export",
        "Guardados para ouvir depois",
        "Os capítulos que você mandou guardar. Ficam com nome de gente e o "
        "programa nunca apaga nenhum sozinho — nem quando o limite estoura.",
        descartavel=False,
    ),
    Diretorio(
        "cache_parse",
        "Texto dos livros",
        "O texto extraído de cada livro. Ocupa pouco. Para livro escaneado "
        "(OCR) esta é a ÚNICA cópia do texto, e refazer leva horas — por isso "
        "não entra em nenhuma limpeza automática.",
        descartavel=False,
    ),
    Diretorio(
        "logs",
        "Registro de funcionamento",
        "O diário do programa, útil só quando algo dá errado. Alguns MB.",
        descartavel=True,
    ),
    Diretorio(
        "config",
        "Suas preferências",
        "O que você mudou na tela de Ajustes. Alguns KB.",
        descartavel=False,
    ),
)

_POR_CHAVE = {
    "dados": dados_usuario,
    "cache_audio": dir_cache_audio,
    "cache_parse": dir_cache_parse,
    "logs": dir_logs,
    "export": dir_export,
    "config": dir_config_usuario,
}


def por_chave(chave: str) -> Path | None:
    """Caminho de uma pasta nossa pelo nome curto. `None` = nao e nossa."""
    fabrica = _POR_CHAVE.get(chave)
    return fabrica() if fabrica else None
