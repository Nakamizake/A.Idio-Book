"""A janela: `pywebview` quando da, navegador quando nao da.

## Por que existe um fallback, e por que ele nao e "melhor que nada"

`pywebview` no Windows usa o **WebView2**, que ja vem com o sistema desde o
Windows 10 recente — e por isso que o instalador do M9 nao embute navegador
nenhum (ver `requirements.txt`). Mas "ja vem" nao e "sempre esta": maquina com
o runtime removido por politica de TI, Windows LTSC antigo, WebView2 corrompido.
Nesses casos abrir no navegador padrao **e a mesma UI, na mesma URL**, sem nada
degradado — o servidor e o mesmo e a pagina e a mesma. Falhar aqui nao pode
virar "o app nao abre".

## O botao X pergunta (decidido com ele em 2026-08-28)

O uso principal e audio de fundo enquanto ele trabalha. Fechar a janela sem
perguntar mataria a leitura no meio; fechar sem parar deixaria um processo
tocando que ele nao sabe como parar. Entao o X **pergunta**, com "nao perguntar
de novo" — e a resposta vai pra camada de config do usuario.

A caixa e **HTML nosso**, dentro da pagina, e nao um dialogo nativo: o
`--fs-base` e o alto contraste que ele configurou tem que valer tambem nessa
caixa. Um `MessageBox` do Windows ignoraria os dois, e ela seria justamente a
janela mais importante de conseguir ler.

`pywebview` deixa isso funcionar porque o evento `closing` pode **cancelar** o
fechamento: cancelamos, mostramos a caixa na pagina, e a pagina decide.
"""

from __future__ import annotations

import contextlib
import logging
import threading
import webbrowser
from typing import Any

log = logging.getLogger(__name__)

TITULO = "A.Idio Book"
LARGURA, ALTURA = 1100, 760
# Menor que isto o layout de duas colunas da Biblioteca nao cabe, e ele nao
# ganha nada arrastando alem — so cortaria a barra do player.
MIN_LARGURA, MIN_ALTURA = 820, 560


class Controle:
    """O que o X faz. Tambem e o objeto que os endpoints `/api/janela` acionam.

    `decidir()` le `app.janela.ao_fechar` na hora (e nao no construtor) porque
    ele pode mudar a preferencia na propria caixa que este objeto abriu.
    """

    def __init__(self, decidir: Any) -> None:
        self._decidir = decidir
        self._janela: Any = None
        self._saindo = False

    def registrar(self, janela: Any) -> None:
        self._janela = janela

    # -- o gancho do pywebview --------------------------------------------- #
    def ao_fechar(self) -> bool:
        """`True` deixa fechar, `False` cancela. Chamado pelo `closing`.

        ⚠️ **Nada aqui dentro pode bloquear.** Isto roda na thread da GUI (o
        `closing` do pywebview e `Event(self, True)`, ou seja `should_lock`, e
        por isso e chamado em linha no `FormClosing` do WinForms). A thread da
        GUI e quem bombeia a fila de mensagens do Windows: parada ela, a janela
        inteira congela — o X nao responde, nem o arrastar, nem nada, e a unica
        saida vira o "Finalizar tarefa" do Windows.

        Foi exatamente o que aconteceu (relatado em 2026-09-25: "quando clico
        pra fechar, o app trava completamente, tenho q ficar clicando ate o
        windows conseguir parar"). `evaluate_js` manda o script pro WebView2 e
        espera num semaforo que so e liberado pela continuacao da Task — e essa
        continuacao esta agendada no `syncContextTaskScheduler`, isto e, **na
        propria thread da GUI**. Ela esta parada no semaforo esperando a si
        mesma. Deadlock permanente, toda vez, nao intermitente.

        Medido com uma janela de verdade: bloqueando, o `evaluate_js` nunca
        retorna (matei em 12 s); numa thread a parte, retorna na hora.
        """
        if self._saindo or self._janela is None:
            return True

        acao = self._decidir()
        if acao == "sair":
            return True
        if acao == "continuar":
            self.esconder()
            return False

        # Cancela o fechamento AGORA e pergunta fora da thread da GUI, senao
        # ela nao roda o script que a caixa precisa pra aparecer.
        threading.Thread(target=self._perguntar, name="pergunta-saida", daemon=True).start()
        return False

    # `window.App` NAO existe: `app.js` declara `const App = ...` no topo, e
    # declaracao lexical global nao vira propriedade do objeto global (isto e o
    # padrao ES, nao capricho do WebView2 — `var` viraria, `const` nao).
    # `window.App && ...` entao dava `undefined` caladinho, sem excecao: a caixa
    # nunca aparecia e o X ficava inerte. `typeof` le o BINDING, que existe.
    #
    # E devolve `true` no fim de proposito. Sem um sim explicito nao da pra
    # distinguir "mostrei a caixa" de "nao tinha caixa nenhuma pra mostrar", e
    # foi exatamente nessa diferenca que o X parou de funcionar.
    _PEDIR_CAIXA = (
        "typeof App !== 'undefined' && typeof App.perguntarSaida === 'function'"
        " && (App.perguntarSaida(), true)"
    )

    def _perguntar(self) -> None:
        """Mostra a caixa de saida na pagina. Roda fora da thread da GUI."""
        try:
            # A caixa e HTML nosso: o tamanho de fonte e o alto contraste dele
            # valem nela tambem, o que um MessageBox do Windows ignoraria.
            mostrou = self._janela.evaluate_js(self._PEDIR_CAIXA)
        except Exception:  # noqa: BLE001 - pagina morta/nao carregada
            log.exception("nao consegui perguntar na pagina")
            mostrou = False

        if not mostrou:
            # Ja cancelamos o fechamento la em cima, entao "deixar fechar" aqui
            # nao e mais devolver `True`: e fechar de fato. Sem isto o X fica
            # inerte, que e pior que fechar sem perguntar — ele clica, clica, e
            # so o Gerenciador de Tarefas resolve.
            log.warning("a pagina nao mostrou a caixa de saida; fechando sem perguntar")
            self.sair()

    # -- o que a pagina manda fazer ---------------------------------------- #
    def sair(self) -> None:
        self._saindo = True
        if self._janela is not None:
            with _tolerando("destruir a janela"):
                self._janela.destroy()

    def esconder(self) -> None:
        """MINIMIZA, nao esconde — e a diferenca importa.

        Escondida de verdade (`hide()`), sem icone na bandeja, ele nao teria
        como trazer a janela de volta nem como parar o audio a nao ser pelo
        Gerenciador de Tarefas. Minimizada, o botao na barra de tarefas e o
        caminho de volta, e nao custa dependencia nenhuma (ele nao pediu
        bandeja, e bandeja e um pacote a mais no instalador).
        """
        if self._janela is not None:
            with _tolerando("minimizar a janela"):
                self._janela.minimize()


@contextlib.contextmanager
def _tolerando(oque: str):
    """Falha de janela nunca derruba o app — o audio continua tocando."""
    try:
        yield
    except Exception:  # noqa: BLE001 - a janela pode ja ter sumido
        log.exception("nao consegui %s", oque)


def abrir(url: str, *, controle: Controle | None = None) -> bool:
    """Abre a janela nativa. `True` se abriu; `False` se caiu pro navegador."""
    try:
        import webview
    except Exception as exc:  # noqa: BLE001 - pywebview ausente ou quebrado
        log.warning("pywebview indisponivel (%s); abrindo no navegador", exc)
        return _no_navegador(url)

    try:
        janela = webview.create_window(
            TITULO,
            url,
            width=LARGURA,
            height=ALTURA,
            min_size=(MIN_LARGURA, MIN_ALTURA),
            text_select=True,  # ele vai querer copiar um trecho do livro
        )
        if controle is not None:
            controle.registrar(janela)
            janela.events.closing += controle.ao_fechar
        # `webview.start()` BLOQUEIA a thread principal ate a janela fechar, e
        # no Windows tem que ser a principal mesmo — dai o servidor viver numa
        # thread e nao o contrario.
        webview.start()
        return True
    except Exception as exc:  # noqa: BLE001 - WebView2 ausente, corrompido, etc.
        log.warning("nao consegui abrir a janela (%s); abrindo no navegador", exc)
        return _no_navegador(url)


def _no_navegador(url: str) -> bool:
    """Abre no navegador padrao e segura o processo ate Ctrl+C.

    Segurar e obrigatorio: sem isto o processo terminaria assim que o navegador
    abrisse, e o servidor — que e quem toca o audio — morreria junto com ele.
    """
    try:
        webbrowser.open(url)
    except Exception:  # noqa: BLE001 - sem navegador padrao configurado
        log.exception("nao consegui abrir o navegador")
    # `flush` obrigatorio: a linha seguinte bloqueia pra sempre, e sem descarga
    # explicita o buffer do stdout so sairia no fim do processo — ou seja,
    # NUNCA. O sintoma era um terminal em branco, sem a URL pra colar e sem
    # dizer como parar o programa.
    print(f"\nA.Idio Book aberto no navegador: {url}", flush=True)
    print("Feche esta janela do terminal (ou Ctrl+C) para parar o programa.\n", flush=True)
    # Ctrl+C e a saida esperada aqui, nao um erro: quem chama ja fecha o
    # servidor e grava o progresso no `finally`.
    with contextlib.suppress(KeyboardInterrupt):
        threading.Event().wait()
    return False
