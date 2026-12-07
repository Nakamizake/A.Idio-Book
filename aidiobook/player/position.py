"""Onde ele esta no livro — e em que ordem o livro e falado.

Duas coisas moram aqui, e sao a mesma coisa vista de dois lados:

- **`Position`** e o endereco de uma frase. E o que a UI destaca, o que o
  progresso salva e o que o "continuar de onde parou" restaura.
- **`Trilha`** e a ordem de leitura ja resolvida: a lista linear de frases que
  serao faladas, cada uma com o silencio que vem depois dela.

## Por que a trilha e um objeto, e nao um `for` dentro do player

O documento do M3 e uma arvore (`Document -> Chapter -> Block -> Sentence`) e a
narracao e uma **fita**. Tres coisas separam uma da outra, e as tres tem que
acontecer no mesmo lugar ou desalinham:

1. `caption` sai da fita quando `leitor.pular_legendas` — no Springer sao 28%
   dos blocos, e sao formula e celula de tabela.
2. A pausa depende do **fim de bloco**, nao do fim de frase: fim de paragrafo
   pede `pausa_entre_paragrafos_ms`, o resto pede `pausa_entre_frases_ms`.
3. O `ord` da frase e global e denso **no livro**, mas a fita tem buracos
   (as legendas que sairam). Logo `ord` nao serve de indice de lista — dai o
   `bisect` do `indice_mais_proximo`.

O `render` do M4 fazia (1) e (2) por conta propria dentro da CLI. Agora e daqui
que os dois saem, senao o MP3 renderizado e o que o player toca podem divergir
em pausa e em quais blocos entram — divergencia que ninguem ve no codigo e que
aparece como "o MP3 e o app tem duracoes diferentes".

## `ord` nao e indice, e e de proposito

`ord` enderreca o **cache de audio** (`cap0003.pcm` + o `ord` no indice), entao
ele tem que ser estavel para o mesmo texto e o mesmo parser. Indice na trilha e
outra coisa: muda se `pular_legendas` mudar. Nunca guarde indice de trilha em
disco; guarde `ord` (e o texto da frase, ver `reencontrar`).
"""

from __future__ import annotations

import bisect
import re
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING

from aidiobook.player.audiocache import Passo

if TYPE_CHECKING:  # pragma: no cover - so anotacao
    from collections.abc import Iterator

    from aidiobook.ingest.base import Document, Sentence
    from aidiobook.settings import Leitor


@dataclass(frozen=True)
class Position:
    """O endereco de uma frase no livro.

    Os tres primeiros campos sao para navegar e destacar; `sentence_ord` e o
    identificador de verdade — e ele que nomeia o audio no cache e que vai pro
    progresso salvo. Os outros tres viram invalidos se o parser mudar; o `ord`
    tambem, mas a versao do parser esta no caminho do cache justamente para que
    essa mudanca seja detectavel em vez de silenciosa.
    """

    chapter_idx: int
    block_idx: int
    sentence_idx: int
    sentence_ord: int


@dataclass(frozen=True)
class Etapa:
    """Uma frase na fita: o que falar, e quanto silencio deixar depois."""

    pos: Position
    frase: Sentence
    pausa_ms: int

    @property
    def ord(self) -> int:
        return self.pos.sentence_ord

    @property
    def capitulo(self) -> int:
        return self.pos.chapter_idx

    def passo(self) -> Passo:
        """A forma que o `audiocache` entende (so `ord` + pausa)."""
        return Passo(ord=self.ord, pausa_ms=self.pausa_ms)


class Trilha:
    """A ordem de leitura de um livro inteiro, ja linearizada.

    Imutavel depois de montada. O player guarda um indice inteiro nela e o
    move; tudo o mais (capitulo atual, %, proxima frase) sai daqui.
    """

    def __init__(self, etapas: list[Etapa]) -> None:
        self._etapas: tuple[Etapa, ...] = tuple(etapas)
        self._ords: list[int] = [e.ord for e in self._etapas]

        # Onde cada capitulo comeca NA TRILHA. Um capitulo so de legendas
        # simplesmente nao aparece aqui — e por isso a navegacao por capitulo
        # itera esta lista em vez de fazer `cap +/- 1`, que pularia pro vazio.
        self._inicio: dict[int, int] = {}
        for i, etapa in enumerate(self._etapas):
            self._inicio.setdefault(etapa.capitulo, i)
        self.capitulos: tuple[int, ...] = tuple(self._inicio)

        # Progresso por CARACTERE e nao por frase: as frases variam de 12 a 400
        # caracteres, entao contar frase faria a barra andar em solavancos.
        acumulado, total = [], 0
        for etapa in self._etapas:
            acumulado.append(total)
            total += max(1, len(etapa.frase.speech))
        self._acumulado = acumulado
        self._chars = total
        # Onde cada capitulo TERMINA, na mesma conta de caracteres. Capitulos
        # sao contiguos na fita, entao o fim de um e o comeco do seguinte.
        self._fim_chars: dict[int, int] = {}
        for k, cap in enumerate(self.capitulos):
            prox = self.capitulos[k + 1] if k + 1 < len(self.capitulos) else None
            self._fim_chars[cap] = acumulado[self._inicio[prox]] if prox is not None else total

    # -- sequencia ---------------------------------------------------------- #
    def __len__(self) -> int:
        return len(self._etapas)

    def __getitem__(self, i: int) -> Etapa:
        return self._etapas[i]

    def __iter__(self) -> Iterator[Etapa]:
        return iter(self._etapas)

    @property
    def vazia(self) -> bool:
        return not self._etapas

    def passos(self, capitulo: int) -> list[Passo]:
        """A trilha de um capitulo no formato do `audiocache.escrever_mp3`."""
        return [e.passo() for e in self._etapas if e.capitulo == capitulo]

    def do_capitulo(self, capitulo: int) -> list[Etapa]:
        return [e for e in self._etapas if e.capitulo == capitulo]

    # -- enderecamento ------------------------------------------------------ #
    def indice_de_ord(self, ord_: int) -> int | None:
        """Indice exato de um `ord`, ou `None` se ele nao esta na fita."""
        i = bisect.bisect_left(self._ords, ord_)
        if i < len(self._ords) and self._ords[i] == ord_:
            return i
        return None

    def indice_mais_proximo(self, ord_: int) -> int:
        """Indice de um `ord`, caindo no vizinho quando ele nao esta na fita.

        Existe por dois motivos reais: retomar num `ord` que virou legenda
        depois de `pular_legendas` mudar, e o `--de` da CLI, onde ele digita um
        numero qualquer. Nunca falha — a alternativa (recusar) seria travar a
        leitura por causa de um detalhe de configuracao.
        """
        if not self._ords:
            return 0
        i = bisect.bisect_left(self._ords, ord_)
        if i >= len(self._ords):
            return len(self._ords) - 1
        if i > 0 and abs(self._ords[i - 1] - ord_) <= abs(self._ords[i] - ord_):
            return i - 1
        return i

    def inicio_do_capitulo(self, capitulo: int) -> int | None:
        return self._inicio.get(capitulo)

    def capitulo_seguinte(self, indice: int) -> int | None:
        """Indice da 1a frase do proximo capitulo COM conteudo falavel."""
        atual = self._etapas[indice].capitulo if 0 <= indice < len(self._etapas) else -1
        for cap in self.capitulos:
            if cap > atual:
                return self._inicio[cap]
        return None

    def capitulo_anterior(self, indice: int, *, recuo_ms: int = 3000) -> int | None:
        """Indice do inicio do capitulo anterior — ou do atual, se ja andamos.

        O `recuo_ms` reproduz o comportamento que todo player tem e que ninguem
        documenta: "capitulo anterior" no meio de um capitulo volta pro comeco
        DESTE, e so leva pro anterior se voce acabou de comecar. Aqui a conta e
        por frases faladas, nao por tempo, porque o player nao sabe a duracao
        antes de sintetizar — ~3 frases e a aproximacao de 3 s.
        """
        if not self._etapas:
            return None
        indice = max(0, min(indice, len(self._etapas) - 1))
        atual = self._etapas[indice].capitulo
        comeco = self._inicio[atual]
        if indice - comeco > max(1, recuo_ms // 1000):
            return comeco
        anteriores = [c for c in self.capitulos if c < atual]
        return self._inicio[anteriores[-1]] if anteriores else comeco

    # -- progresso ---------------------------------------------------------- #
    def percentual(self, indice: int) -> float:
        """0.0 .. 1.0 por caractere falado (ver o construtor)."""
        if not self._etapas or self._chars <= 0:
            return 0.0
        i = max(0, min(indice, len(self._etapas) - 1))
        return self._acumulado[i] / self._chars

    def percentual_no_capitulo(self, indice: int) -> float:
        """0.0 .. 1.0 dentro do capitulo da frase, pela mesma conta do livro.

        E a barra do player (decisao dele, 2026-12-07): num livro de milhares
        de frases o percentual do LIVRO anda menos de 0,1% por frase e parece
        parado. Sem tempo estimado de proposito: a duracao so existe depois de
        narrar, e um numero chutado na tela seria pior que nenhum.
        """
        if not self._etapas:
            return 0.0
        i = max(0, min(indice, len(self._etapas) - 1))
        cap = self._etapas[i].capitulo
        comeco = self._acumulado[self._inicio[cap]]
        tamanho = self._fim_chars[cap] - comeco
        return (self._acumulado[i] - comeco) / tamanho if tamanho > 0 else 0.0

    def posicao(self, indice: int) -> Position:
        i = max(0, min(indice, len(self._etapas) - 1))
        return self._etapas[i].pos


# --------------------------------------------------------------------------- #
#  Montagem
# --------------------------------------------------------------------------- #
def montar(doc: Document, leitor: Leitor) -> Trilha:
    """Achata o documento na ordem em que ele sera falado.

    A pausa longa vai na **ultima frase do bloco** e nao "no fim do capitulo":
    e a transicao de paragrafo que o ouvido usa pra saber que uma ideia acabou.
    """
    etapas: list[Etapa] = []
    for cap in doc.chapters:
        for bloco in cap.blocks:
            if not bloco.narravel and leitor.pular_legendas:
                continue
            ultima = len(bloco.sentences) - 1
            for i, frase in enumerate(bloco.sentences):
                pausa = (
                    leitor.pausa_entre_paragrafos_ms
                    if i == ultima
                    else leitor.pausa_entre_frases_ms
                )
                etapas.append(
                    Etapa(
                        pos=Position(
                            chapter_idx=cap.idx,
                            block_idx=bloco.idx,
                            sentence_idx=i,
                            sentence_ord=frase.ord,
                        ),
                        frase=frase,
                        pausa_ms=pausa,
                    )
                )
    return Trilha(etapas)


# --------------------------------------------------------------------------- #
#  Resgate: o arquivo mudou, o `ord` nao vale mais
# --------------------------------------------------------------------------- #
_ESPACO = re.compile(r"\s+")


def _achatar(texto: str) -> str:
    """Compara texto ignorando acento, caixa, espaco e pontuacao.

    Agressivo de proposito: quem chama isto ja sabe que o arquivo mudou, e o
    inimigo aqui e a diferenca cosmetica (aspa curva virou reta, o cleaner
    passou a juntar um fragmento). Falso positivo custa uma frase de diferenca
    na retomada; falso negativo custa perder o lugar num livro de 10 h.
    """
    sem_acento = unicodedata.normalize("NFKD", texto)
    limpo = "".join(c for c in sem_acento if not unicodedata.combining(c))
    limpo = "".join(c if c.isalnum() or c.isspace() else " " for c in limpo)
    return _ESPACO.sub(" ", limpo).strip().casefold()


def reencontrar(trilha: Trilha, texto: str, *, perto_de: int = 0) -> int | None:
    """Acha de novo a frase salva, quando o `ord` dela nao vale mais.

    O `book_id` muda se o conteudo do arquivo mudar (§3 do PLANO), e o progresso
    guarda `Position` **mais o texto da frase** justamente por isto. Busca do
    `perto_de` pra fora porque o caso comum e o arquivo ter sido re-salvo com
    poucas frases a mais no comeco: a frase certa esta a alguns indices de
    distancia, e varrer o livro inteiro acharia primeiro uma repeticao boba
    ("— Sim. ") a mil frases dali.
    """
    alvo = _achatar(texto)
    if not alvo or trilha.vazia:
        return None

    centro = max(0, min(perto_de, len(trilha) - 1))
    for passo in range(len(trilha)):
        # Tupla e nao conjunto: com empate (a mesma frase repetida dos dois
        # lados) o resultado tem que ser sempre o mesmo, senao "continuar de
        # onde parou" cai num lugar diferente a cada abertura.
        for i in (centro - passo, centro + passo):
            if 0 <= i < len(trilha) and _achatar(trilha[i].frase.text) == alvo:
                return i
    return None
