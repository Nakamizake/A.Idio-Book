"""Logging do A.Idio Book: arquivo rotativo + console opcional.

A LucyChan usa `rich.print` como log e `except Exception: pass` como
tratamento de erro. **Aqui nao.** Quem usa este app e um nao-desenvolvedor a
quilometros de distancia: falha continua nao derrubando o app (isso e
requisito), mas precisa **ficar registrada em disco**, senao nao existe como
diagnosticar nada na maquina dele.

O log vive em `<dados do usuario>\\logs\\` — hoje, por padrao, dentro da propria
pasta do programa (ver o cabecalho de `paths.py`); no `%LOCALAPPDATA%` quando
gravar ali nao for possivel.
"""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler

from aidiobook.paths import dados_usuario, dir_logs, modo_portatil, perfil_abandonado

ARQUIVO = "aidiobook.log"
BYTES_POR_ARQUIVO = 1_000_000
QUANTOS_ARQUIVOS = 3

_FORMATO = "%(asctime)s %(levelname)-7s %(name)-24s %(message)s"
_configurado = False


class SemRuidoDoFonemizador(logging.Filter):
    """Cala UMA mensagem do `phonemizer`, e so ela.

    ## O que ela e, e por que nao e defeito

    `words count mismatch on 100.0% of the lines (1/1)`. O `phonemizer` conta
    as palavras que entraram e as que sairam fonemizadas; quando os dois numeros
    diferem, avisa. Em portugues eles diferem **o tempo todo**, por duas razoes
    que sao o espeak acertando:

    1. **Elisao.** `"para que"` sai como `pˌaɾækj` — uma palavra fonetica so, que
       e exatamente como se fala ("pra-que"). `"desde que"` vira `dˈesdʒiki`.
    2. **Travessao.** `"- E o outro?"` sai `i u ˈowtrʊ?` — o traco nao gera
       fonema nenhum, e nao deveria mesmo. Em romance isto e constante: o
       travessao ABRE FALA em portugues.

    Medido em 1.500 frases reais de `A Queda dos Anjos`: **12% avisam** — 155
    por travessao, 25 por elisao. Conferi a saida fonetica das duas familias
    palavra por palavra: nada se perde, so a CONTAGEM diverge.

    ## Por que filtrar em vez de baixar o nivel do logger inteiro

    Porque o `phonemizer` tambem avisa sobre **troca de idioma** (uma palavra
    que o espeak decidiu ler noutra lingua), e isso *e* sinal de qualidade —
    e justamente o tipo de coisa que explica "essa palavra saiu esquisita".
    `logging.getLogger("phonemizer").setLevel(ERROR)` mataria as duas.

    ## Por que isso importa

    Uma linha a cada 8 frases, num `RotatingFileHandler` de 1 MB x 3: o log
    dele vira um carrossel de aviso inofensivo, e o erro de verdade sai pela
    outra ponta antes de alguem poder ler. O arquivo existe pra diagnosticar a
    maquina dele a distancia — encher de ruido e o mesmo que nao ter.
    """

    def filter(self, registro: logging.LogRecord) -> bool:
        # `getMessage()` e nao `msg`: o texto so existe depois de aplicar os
        # `%s`, e e no texto que a frase aparece.
        return "words count mismatch" not in registro.getMessage()


def configurar(nivel: int | str = logging.INFO, *, console: bool = True) -> None:
    """Instala os handlers na raiz. Idempotente.

    Idempotente de proposito: a CLI, os testes e (no M6) o servidor da UI
    podem chamar isto pelo mesmo processo, e duplicar handler significa cada
    linha aparecer duas vezes no arquivo.
    """
    global _configurado
    if _configurado:
        return

    raiz = logging.getLogger()
    raiz.setLevel(nivel)
    formato = logging.Formatter(_FORMATO, datefmt="%Y-%m-%d %H:%M:%S")

    # No LOGGER dele, nao nos nossos handlers: assim o filtro vale mesmo se
    # alguem (um teste, o pytest) instalar outro handler na raiz depois.
    logging.getLogger("phonemizer").addFilter(SemRuidoDoFonemizador())

    try:
        arquivo = RotatingFileHandler(
            dir_logs() / ARQUIVO,
            maxBytes=BYTES_POR_ARQUIVO,
            backupCount=QUANTOS_ARQUIVOS,
            encoding="utf-8",
        )
        arquivo.setFormatter(formato)
        raiz.addHandler(arquivo)
    except OSError as erro:
        # Disco cheio, permissao, perfil corrompido: nao ter log e ruim, nao
        # abrir o app e pior. Avisa no console e segue.
        print(f"[aviso] nao foi possivel abrir o log em disco: {erro}", file=sys.stderr)

    # `sys.stderr is None` e o executavel do PyInstaller em modo janela: nao ha
    # console pra onde escrever. Nao e crash — o `logging` engole o erro do
    # handler —, mas seria uma excecao levantada e engolida A CADA LINHA de log,
    # num app que loga o tempo todo. O arquivo continua sendo escrito.
    if console and sys.stderr is not None:
        # stderr, nao stdout: `python main.py scan --json` tem que poder ser
        # canalizado pra outro programa sem o log no meio do JSON.
        tela = logging.StreamHandler(stream=sys.stderr)
        tela.setFormatter(formato)
        raiz.addHandler(tela)

    _configurado = True

    # Primeira linha de todo log: ONDE este processo esta escrevendo. Diagnostico
    # a distancia comeca por saber em qual pasta olhar — e agora ha duas.
    meu = logging.getLogger(__name__)
    meu.info("dados do usuario em %s (portatil=%s)", dados_usuario(), modo_portatil())
    antigo = perfil_abandonado()
    if antigo is not None:
        meu.warning(
            "modo portatil ligado, mas ainda ha dados da instalacao anterior em %s "
            "— catalogo, pronuncias e MP3 guardados de la NAO foram movidos",
            antigo,
        )
