"""A thread da GUI nao pode ser bloqueada por nada que o `closing` faca.

Ele relatou em 2026-09-25: "quando clico pra fechar, o app esta travando
completamente, tenho q ficar clicando ate o windows conseguir parar". Nao era
lentidao nem azar — era deadlock certo, toda vez.

O `closing` do pywebview e `Event(self, True)` (`should_lock`), entao o handler
roda EM LINHA no `FormClosing` do WinForms, na thread que bombeia a fila de
mensagens do Windows. `evaluate_js` manda o script pro WebView2 e espera num
semaforo liberado pela continuacao da Task — agendada no
`syncContextTaskScheduler`, isto e, nessa MESMA thread. Ela espera a si mesma.

Reproduzido numa janela de verdade antes da correcao: `evaluate_js` nunca
retornou (matei em 12 s). Com a pergunta fora da thread da GUI, a janela
continuou respondendo e fechou limpa nos dois caminhos (`perguntar` e
`continuar`).

Estes testes usam uma janela DUBLE que bloqueia igual a real, porque abrir
WebView2 no pytest nao e possivel — mas o que eles prendem e exatamente o que
quebrava: *quem* chama `evaluate_js`.
"""

from __future__ import annotations

import threading

from aidiobook.ui.janela import Controle


class JanelaQueTrava:
    """Duble da janela real: `evaluate_js` so volta quando alguem destravar.

    E o comportamento do WebView2 quando chamado da thread da GUI — a diferenca
    e que aqui ha um jeito de sair, senao o teste e que travaria.
    """

    def __init__(self) -> None:
        self.destravar = threading.Event()
        self.chamou_em: str = ""
        self.destruida = False
        self.minimizada = False

    def evaluate_js(self, script: str) -> None:
        self.chamou_em = threading.current_thread().name
        # Se `ao_fechar` chamar isto direto, e a thread da GUI que espera aqui.
        self.destravar.wait(timeout=5)

    def destroy(self) -> None:
        self.destruida = True

    def minimize(self) -> None:
        self.minimizada = True


class JanelaQuebrada:
    """A pagina morreu: `evaluate_js` levanta."""

    def __init__(self) -> None:
        self.destruida = False

    def evaluate_js(self, script: str) -> None:
        raise RuntimeError("a pagina nao esta carregada")

    def destroy(self) -> None:
        self.destruida = True


def test_ao_fechar_NAO_bloqueia_a_thread_que_o_chamou():
    """O teste que falha contra o codigo antigo.

    Antes, `ao_fechar` chamava `evaluate_js` em linha e so voltava quando o
    script respondesse — na janela real, nunca. Aqui isso apareceria como
    `ao_fechar` demorando os 5 s do duble; a janela de 2 s reprova.
    """
    janela = JanelaQueTrava()
    controle = Controle(lambda: "perguntar")
    controle.registrar(janela)

    voltou = threading.Event()

    def chamar_como_a_gui_chama() -> None:
        controle.ao_fechar()
        voltou.set()

    gui = threading.Thread(target=chamar_como_a_gui_chama, name="gui-falsa")
    gui.start()
    assert voltou.wait(timeout=2.0), "ao_fechar prendeu a thread da GUI — a janela congela"
    janela.destravar.set()
    gui.join(timeout=5)


def test_a_pergunta_acontece_em_OUTRA_thread():
    """Nao basta voltar rapido: a caixa tem mesmo que ser pedida."""
    janela = JanelaQueTrava()
    janela.destravar.set()  # responde na hora
    controle = Controle(lambda: "perguntar")
    controle.registrar(janela)

    assert controle.ao_fechar() is False, "tem que CANCELAR o fechamento pra poder perguntar"
    for _ in range(100):
        if janela.chamou_em:
            break
        threading.Event().wait(0.02)
    assert janela.chamou_em, "ninguem chegou a pedir a caixa"
    assert janela.chamou_em != threading.current_thread().name


def test_pagina_quebrada_FECHA_em_vez_de_deixar_o_X_inerte():
    """O contrapeso da correcao, e a parte facil de errar.

    Antes, falhar em perguntar devolvia `True` e o pywebview fechava. Agora o
    fechamento ja foi cancelado quando descobrimos a falha, entao devolver
    coisa nenhuma adianta: tem que fechar de fato. Sem isto o X ficaria inerte
    com a pagina quebrada — trocariamos um travamento por outro.
    """
    janela = JanelaQuebrada()
    controle = Controle(lambda: "perguntar")
    controle.registrar(janela)

    assert controle.ao_fechar() is False
    for _ in range(100):
        if janela.destruida:
            break
        threading.Event().wait(0.02)
    assert janela.destruida, "a pagina morreu e o X nao fecha mais nada"


def test_continuar_minimiza_e_nao_pergunta_nada():
    """Quem ja marcou "nao perguntar de novo" nao passa nem perto do js."""
    janela = JanelaQueTrava()
    controle = Controle(lambda: "continuar")
    controle.registrar(janela)

    assert controle.ao_fechar() is False
    assert janela.minimizada
    assert janela.chamou_em == ""


def test_sair_deixa_fechar_na_hora():
    janela = JanelaQueTrava()
    controle = Controle(lambda: "sair")
    controle.registrar(janela)
    assert controle.ao_fechar() is True
    assert janela.chamou_em == ""


def test_segundo_fechamento_nao_repergunta():
    """`sair()` chama `destroy()`, que dispara `closing` de novo.

    Sem a trava `_saindo` isso vira laco: perguntar -> sair -> closing ->
    perguntar. Medi esse laco no repro antes de usar o `Controle` real.
    """
    janela = JanelaQueTrava()
    controle = Controle(lambda: "perguntar")
    controle.registrar(janela)
    controle.sair()
    assert controle.ao_fechar() is True


# --------------------------------------------------------------------------- #
#  A caixa que nao aparece e PIOR que a caixa que da erro
# --------------------------------------------------------------------------- #
class JanelaMuda:
    """`evaluate_js` funciona, nao levanta — e nao faz nada.

    Era o caso real: `app.js` declara `const App = ...`, e declaracao lexical
    global nao vira propriedade do objeto global. `window.App && ...` dava
    `undefined` caladinho. Medido no WebView2 com a pagina de verdade:
    `typeof window.App` = "undefined", `typeof App` = "object".
    """

    def __init__(self, devolve=None) -> None:
        self.devolve = devolve
        self.destruida = False
        self.scripts: list[str] = []

    def evaluate_js(self, script: str):
        self.scripts.append(script)
        return self.devolve

    def destroy(self) -> None:
        self.destruida = True


def test_caixa_que_nao_aparece_FECHA_em_vez_de_deixar_o_X_inerte():
    """O teste que falha contra a versao anterior desta correcao.

    Ele relatou no mesmo dia: "Agr o X n funciona kkk apertei e n fecha".
    Trocar o deadlock por um X inerte seria trocar seis por meia duzia — e sem
    excecao nenhuma pra avisar, porque `undefined` nao levanta nada.
    """
    janela = JanelaMuda(devolve=None)
    controle = Controle(lambda: "perguntar")
    controle.registrar(janela)

    assert controle.ao_fechar() is False
    for _ in range(100):
        if janela.destruida:
            break
        threading.Event().wait(0.02)
    assert janela.destruida, "a caixa nao apareceu e o X nao fecha nada"


def test_caixa_que_APARECE_nao_fecha_nada_sozinha():
    """O contrapeso: com a caixa na tela, quem decide e ele, nao nos."""
    janela = JanelaMuda(devolve=True)
    controle = Controle(lambda: "perguntar")
    controle.registrar(janela)

    assert controle.ao_fechar() is False
    threading.Event().wait(0.3)
    assert not janela.destruida, "fechou sem esperar a resposta dele"


def test_o_script_nao_depende_de_window_ponto_App():
    """Prende a causa, nao so o sintoma.

    `window.App` e undefined na pagina real (medido no WebView2). Um `window.`
    que volte aqui faz a caixa sumir de novo, em silencio.
    """
    janela = JanelaMuda(devolve=True)
    controle = Controle(lambda: "perguntar")
    controle.registrar(janela)
    controle.ao_fechar()
    for _ in range(100):
        if janela.scripts:
            break
        threading.Event().wait(0.02)
    script = janela.scripts[0]
    assert "window.App" not in script
    assert "typeof App" in script
