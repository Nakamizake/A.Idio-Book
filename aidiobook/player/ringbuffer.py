"""O ring entre quem sintetiza e quem toca. Logica pura, testavel headless.

Duas threads, dois contratos diferentes, e a assimetria e o ponto do modulo:

- **O produtor (feeder) pode bloquear.** Ele espera quando o ring esta cheio —
  e assim que "nao renderize o livro inteiro na RAM" vira comportamento em vez
  de intencao. Sem isso, um livro de 10 h caberia inteiro na memoria antes da
  primeira pausa.
- **O consumidor (callback de audio) NUNCA bloqueia e NUNCA levanta.** Ele roda
  numa thread do PortAudio com deadline de milissegundos; um `lock` disputado,
  uma alocacao grande ou uma excecao ali viram estalo no alto-falante. Faltou
  audio? Preenche zeros, conta o underrun e segue — jamais `CallbackStop`.

## A geracao, que e o detalhe que faz o seek nao vazar

Depois de um seek, o feeder pode ter uma frase **ja sintetizada** na mao,
produzida antes do salto. Empurra-la no ring faria o player falar a frase
antiga depois de pular. O contador de geracao resolve nos dois pontos onde o
bloco velho poderia entrar: ao chamar `por()` e ao **acordar** de uma espera
dentro dele (que e o caso que se esquece — a thread estava parada justamente
quando o mundo mudou).

## Por que o ring e de blocos e nao de amostras

Um ring de amostras cru seria mais simples, mas perderia de qual frase cada
amostra veio — e a posicao reportada a UI tem que sair **do callback**, nao do
feeder, senao o texto destacado corre na frente do alto-falante pelo tamanho
inteiro do buffer (30 s de livro adiantado). Guardar `(ord, audio)` custa uma
`deque` e resolve isso de graca.
"""

from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class Bloco:
    """O audio de UMA frase (ja com a pausa dela no fim) e de onde ele veio."""

    ord: int
    audio: np.ndarray  # float32 mono
    geracao: int

    def __len__(self) -> int:
        return len(self.audio)


class RingBuffer:
    """Fila limitada de blocos de audio, com corte por geracao.

    `capacidade_amostras` e o teto; um bloco sozinho maior que o teto entra
    assim mesmo **se o ring estiver vazio** (senao uma frase de 40 s num ring de
    30 s travaria o feeder pra sempre — e frase longa existe: o `segmenter` corta
    em 400 caracteres, mas uma citacao sem pontuacao chega la).
    """

    def __init__(self, capacidade_amostras: int) -> None:
        self.capacidade = max(1, int(capacidade_amostras))
        self._cond = threading.Condition(threading.Lock())
        self._blocos: deque[Bloco] = deque()
        self._offset = 0  # amostras ja drenadas do bloco da frente
        self._amostras = 0
        self._geracao = 0
        self._fechado = False
        self._fim = False

        # Contadores de diagnostico. O painel do `play` mostra `underruns`
        # porque "o audio nao engasgou" e criterio do M5, e criterio que so se
        # confere de ouvido e criterio que ninguem confere.
        self.underruns = 0
        self.amostras_tocadas = 0
        self._ord_saindo: int | None = None

    # -- estado ------------------------------------------------------------- #
    @property
    def geracao(self) -> int:
        with self._cond:
            return self._geracao

    @property
    def amostras(self) -> int:
        """Quanto audio esta represado agora."""
        with self._cond:
            return self._amostras

    def segundos(self, sample_rate: int) -> float:
        return self.amostras / sample_rate if sample_rate else 0.0

    @property
    def ord_saindo(self) -> int | None:
        """A frase que o alto-falante esta tocando AGORA (nao a que o feeder
        esta preparando). E daqui que sai o destaque da UI."""
        return self._ord_saindo

    @property
    def ord_na_frente(self) -> int | None:
        """A frase do primeiro bloco ainda na fila — a PROXIMA a sair.

        Existe pro instante entre `tocar()` e a primeira amostra deixar o ring:
        ali `ord_saindo` ainda e `None`, e cair no cursor do feeder so esta
        certo enquanto os dois coincidem. Com o cache de audio **quente** eles
        nao coincidem — o feeder enche os 30 s do ring em milissegundos, sem
        sintetizar nada —, e o destaque da UI abria na ULTIMA frase do capitulo
        pra so depois voltar pra primeira. Defeito que nao aparece na primeira
        leitura de um livro, so na segunda.
        """
        with self._cond:
            return self._blocos[0].ord if self._blocos else None

    @property
    def fim(self) -> bool:
        """O produtor ja disse que acabou (pode haver audio por tocar ainda)."""
        with self._cond:
            return self._fim

    @property
    def terminou(self) -> bool:
        with self._cond:
            return self._fim and not self._blocos

    @property
    def vazio(self) -> bool:
        with self._cond:
            return not self._blocos

    # -- produtor ----------------------------------------------------------- #
    def por(self, bloco: Bloco, *, timeout: float | None = None) -> bool:
        """Enfileira um bloco, esperando se preciso. `False` = nao entrou.

        `False` significa "descarte isto": ring fechado, geracao vencida
        (houve seek) ou tempo esgotado. Nunca e erro — as tres sao situacoes
        normais de um player.
        """
        with self._cond:
            if self._fechado or bloco.geracao != self._geracao:
                return False

            n = len(bloco.audio)
            while self._blocos and self._amostras + n > self.capacidade:
                if not self._cond.wait(timeout):
                    return False
                # Reconferido DEPOIS de acordar: a espera e exatamente a janela
                # em que um seek acontece.
                if self._fechado or bloco.geracao != self._geracao:
                    return False

            self._blocos.append(bloco)
            self._amostras += n
            self._cond.notify_all()
            return True

    def marcar_fim(self, geracao: int) -> None:
        """O feeder chegou ao fim do livro. Ignorado se ja houve seek."""
        with self._cond:
            if geracao == self._geracao:
                self._fim = True
                self._cond.notify_all()

    # -- consumidor --------------------------------------------------------- #
    def drenar(self, n: int, *, contar_underrun: bool = True) -> np.ndarray:
        """Devolve EXATAMENTE `n` amostras, completando com zeros se faltar.

        Sempre `n`, sempre float32, nunca levanta: e o contrato do callback de
        audio. Devolver menos obrigaria o chamador a decidir o que fazer com o
        resto justamente na thread que nao pode decidir nada.

        `contar_underrun=False` para os momentos em que faltar audio e o
        esperado e nao o defeito: o comeco da leitura e o instante seguinte a um
        seek, quando o ring acabou de ser esvaziado de proposito. Um contador
        que soma as duas coisas nao serve pra responder "engasgou?", que e
        justamente a pergunta do M5.
        """
        saida = np.zeros(max(0, int(n)), dtype=np.float32)
        if saida.size == 0:
            return saida

        escrito = 0
        with self._cond:
            while escrito < saida.size and self._blocos:
                bloco = self._blocos[0]
                disponivel = len(bloco.audio) - self._offset
                pega = min(disponivel, saida.size - escrito)
                saida[escrito : escrito + pega] = bloco.audio[self._offset : self._offset + pega]
                escrito += pega
                self._offset += pega
                self._amostras -= pega
                self._ord_saindo = bloco.ord
                if self._offset >= len(bloco.audio):
                    self._blocos.popleft()
                    self._offset = 0

            self.amostras_tocadas += escrito
            if escrito < saida.size and not self._fim and contar_underrun:
                # Faltou audio com o livro ainda correndo: o feeder nao
                # acompanhou. O resto ja e zero (silencio), que e a unica coisa
                # que da pra fazer aqui sem estourar o deadline.
                self.underruns += 1
            self._cond.notify_all()
        return saida

    # -- controle ----------------------------------------------------------- #
    def limpar(self) -> int:
        """Esvazia e **vira a geracao**. Devolve a geracao nova.

        Quem faz seek chama isto e passa a geracao devolvida ao feeder. Tudo o
        que estava em voo com a geracao velha e descartado sozinho.
        """
        with self._cond:
            self._geracao += 1
            self._blocos.clear()
            self._offset = 0
            self._amostras = 0
            self._fim = False
            self._ord_saindo = None
            self._cond.notify_all()
            return self._geracao

    def fechar(self) -> None:
        """Acorda quem estiver bloqueado em `por()`. Idempotente."""
        with self._cond:
            self._fechado = True
            self._cond.notify_all()

    def reabrir(self) -> None:
        """Desfaz o `fechar()`. O player para e volta a tocar no mesmo objeto —
        sem isto, `parar()` seguido de `tocar()` daria um ring que recusa tudo
        pra sempre, e o sintoma seria "o segundo play nao faz nada"."""
        with self._cond:
            self._fechado = False

    @property
    def fechado(self) -> bool:
        with self._cond:
            return self._fechado
