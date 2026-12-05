"""A fila do "deixe este livro pronto" — sintetizar o livro inteiro sem tocar.

## O que isto resolve

Ler um livro pela primeira vez sintetiza enquanto toca. Fica bom com 4 threads,
mas continua sendo trabalho acontecendo enquanto ele ouve — e numa maquina
ocupada e o que faz o audio engasgar. "Preparar" tira a sintese do caminho
critico: ele manda preparar, vai fazer outra coisa, e quando voltar a leitura e
so ler do disco com **CPU ~0**. E o criterio do M7, escrito assim no PLANO.

## Por que reaproveita o `Renderizador` em vez de sintetizar aqui

Porque o `prerender` e **o unico ponto do app que sintetiza**, e isso nao e
arrumacao: e o que faz a restricao no. 2 valer. La estao o lock que serializa a
inferencia (duas sessoes ONNX com `threads: 4` usam 8 nucleos, nao 4), o
throttle de `pausar_se_cpu_acima_de`, o unico escritor do cache e a camada B
que fecha o MP3 do capitulo. Um segundo sintetizador aqui teria que copiar as
quatro coisas — e a que ele esqueceria e sempre a mesma: a chave do cache.

Por isso o preparo e um `Renderizador` com `livro_inteiro=True` (janela = livro
todo) montado por `engine.montar_pecas`, a MESMA funcao que monta o player. Se
a chave divergisse, o preparo encheria uma pasta e a leitura leria outra: o
sintoma seria "preparei o livro e continua lento", sem erro nenhum no log.

## Um livro por vez, e nunca junto com a leitura

A fila e serial e o preparo **para** enquanto houver livro aberto. Nao e
cautela: dois `Renderizador` vivos sao duas sessoes ONNX, que e exatamente o
que a restricao no. 2 proibe. Ele abriu um livro -> o preparo fecha o que
estava fazendo e espera; fechou o livro -> volta de onde parou.

"De onde parou" sai de graca: o cache de audio e indexado por frase e o
`Renderizador` pula o que ja existe. Interromper no meio nao perde trabalho —
perde os segundos de recarregar o modelo.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - so anotacao
    from collections.abc import Callable

    from aidiobook.ingest.base import Document
    from aidiobook.player.prerender import Renderizador
    from aidiobook.settings import Config

log = logging.getLogger(__name__)

# Quanto o supervisor dorme quando nao ha nada a fazer, ou quando esta
# esperando ele fechar o livro. Curto o bastante pra comecar logo depois que
# ele sai da tela do leitor, longo o bastante pra nao aparecer no medidor.
ESPERA_S = 1.0

# De quanto em quanto tempo o andamento e publicado enquanto trabalha. A tela
# mostra "frase 812 de 9.430"; mais rapido que isso e numero piscando.
INTERVALO_AVISO_S = 2.0

# Quantas frases desta sessao antes de arriscar um "faltam X". A primeira frase
# carrega o modelo (~1,5 s medidos), e uma amostra de uma frase extrapolada pra
# um livro de 9.000 erra por horas.
MIN_AMOSTRAS_ETA = 5


@dataclass(frozen=True)
class Pedido:
    """Um livro na fila. `guardar` = exportar os MP3 no fim (M7)."""

    book_id: str
    caminho: Path
    titulo: str = ""
    guardar: bool = False


@dataclass
class Andamento:
    """O que a tela mostra. Um retrato, nunca o objeto vivo."""

    book_id: str = ""
    titulo: str = ""
    estado: str = "parado"
    feitas: int = 0
    total: int = 0
    falhas: int = 0
    cpu: float = 0.0
    # Quanto falta, em segundos. `None` = ainda nao da pra estimar.
    restante_s: float | None = None
    erro: str = ""
    na_fila: list[str] = field(default_factory=list)

    @property
    def por_cento(self) -> float:
        return round(100.0 * self.feitas / self.total, 1) if self.total else 0.0

    def como_dict(self) -> dict:
        return {
            "book_id": self.book_id,
            "titulo": self.titulo,
            "estado": self.estado,
            "feitas": self.feitas,
            "total": self.total,
            "por_cento": self.por_cento,
            "falhas": self.falhas,
            "cpu": round(self.cpu, 1),
            "restante_s": round(self.restante_s) if self.restante_s else None,
            "erro": self.erro,
            "na_fila": list(self.na_fila),
            "trabalhando": bool(self.book_id),
        }


class Preparador:
    """A fila e o supervisor. Um worker, um livro por vez.

    Nasce parado: a thread so sobe no primeiro `enfileirar`. Um app aberto sem
    nada pra preparar nao paga thread nenhuma.
    """

    def __init__(
        self,
        cfg: Config,
        *,
        pode_trabalhar: Callable[[], bool],
        pronuncias: Callable[[], tuple[tuple[str, str], ...]] = tuple,
        avisar: Callable[[Andamento], None] | None = None,
        raiz: Path | None = None,
    ) -> None:
        self.cfg = cfg
        # Por que uma funcao e nao um `bool`: quem sabe se ha livro aberto e o
        # `Runtime`, e ele muda isso a qualquer momento. Guardar o valor aqui
        # seria guardar uma resposta velha.
        self._pode = pode_trabalhar
        self._pronuncias = pronuncias
        self._avisar = avisar
        self._raiz = raiz

        self._lock = threading.RLock()
        self._fila: deque[Pedido] = deque()
        self._cancelados: set[str] = set()
        self._parar = threading.Event()
        self._acordar = threading.Event()
        self._worker: threading.Thread | None = None
        self._andamento = Andamento()

    # -- o que a UI chama --------------------------------------------------- #
    def enfileirar(self, pedido: Pedido) -> dict:
        """Poe na fila (ou avisa que ja estava). Nunca bloqueia."""
        with self._lock:
            self._cancelados.discard(pedido.book_id)
            ja = pedido.book_id in {p.book_id for p in self._fila}
            atual = self._andamento.book_id == pedido.book_id
            if not ja and not atual:
                self._fila.append(pedido)
            self._garantir_worker()
        self._acordar.set()
        self._publicar()
        return {"ok": True, "ja_estava": ja or atual}

    def cancelar(self, book_id: str) -> dict:
        """Tira da fila, ou interrompe o que esta em curso.

        Interromper nao joga fora o que ja foi sintetizado: o cache guarda
        frase a frase e mandar preparar de novo continua de onde parou.
        """
        with self._lock:
            self._cancelados.add(book_id)
            self._fila = deque(p for p in self._fila if p.book_id != book_id)
        self._acordar.set()
        self._publicar()
        return {"ok": True}

    def andamento(self) -> dict:
        with self._lock:
            return self._andamento.como_dict()

    def fechar(self) -> None:
        """Para o supervisor. Idempotente — o `Runtime` chama no fim."""
        self._parar.set()
        self._acordar.set()
        worker = self._worker
        if worker is not None:
            worker.join(timeout=ESPERA_S + 5.0)
            self._worker = None

    # -- supervisor --------------------------------------------------------- #
    def _garantir_worker(self) -> None:
        if self._worker is None and not self._parar.is_set():
            self._worker = threading.Thread(target=self._supervisionar, name="preparo", daemon=True)
            self._worker.start()

    def _supervisionar(self) -> None:
        while not self._parar.is_set():
            pedido = self._proximo()
            if pedido is None:
                self._ocioso()
                self._acordar.clear()
                # Espera acordada: `enfileirar` liga o evento e o trabalho
                # comeca no mesmo instante, sem depender do tamanho do sono.
                self._acordar.wait(ESPERA_S * 5)
                continue

            if not self._pode():
                self._esperando(pedido)
                self._parar.wait(ESPERA_S)
                continue

            try:
                self._preparar(pedido)
            except Exception as exc:  # noqa: BLE001 - preparo nunca derruba o app
                log.exception("preparo de %s falhou", pedido.titulo or pedido.book_id)
                self._marcar(
                    Andamento(
                        estado="parado",
                        titulo=pedido.titulo,
                        erro=f"não consegui preparar: {exc}",
                        na_fila=self._titulos_na_fila(pedido.book_id),
                    )
                )
                self._tirar_da_fila(pedido.book_id)

    def _proximo(self) -> Pedido | None:
        with self._lock:
            return self._fila[0] if self._fila else None

    def _tirar_da_fila(self, book_id: str) -> None:
        with self._lock:
            self._fila = deque(p for p in self._fila if p.book_id != book_id)

    def _titulos_na_fila(self, excluir: str = "") -> list[str]:
        """Quem vem DEPOIS. `excluir` e o livro em curso.

        O livro em curso continua na fila de proposito — e o que faz pausar e
        retomar do mesmo ponto —, mas listar ele como "na fila depois deste"
        e mentira na tela: apareceu em teste dizendo "Na fila depois deste:
        Tec-Pol" enquanto preparava o Tec-Pol.
        """
        with self._lock:
            return [p.titulo or p.book_id[:8] for p in self._fila if p.book_id != excluir]

    # -- um livro ----------------------------------------------------------- #
    def _preparar(self, pedido: Pedido) -> None:
        """Sintetiza o livro inteiro. Sai por fim, pausa, cancelamento ou erro.

        Sair por pausa **deixa o pedido na fila** de proposito: ele fechou o
        livro, o supervisor volta aqui e recomeca deste mesmo ponto.
        """
        from aidiobook.ingest import registry as ingest
        from aidiobook.player import engine as motor

        doc = ingest.abrir(pedido.caminho, book_id=pedido.book_id, pronuncias=self._pronuncias())
        if doc is None or not doc.chapters:
            self._tirar_da_fila(pedido.book_id)
            self._marcar(
                Andamento(
                    titulo=pedido.titulo,
                    estado="parado",
                    erro="não consegui extrair texto deste livro",
                    na_fila=self._titulos_na_fila(pedido.book_id),
                )
            )
            return

        titulo = pedido.titulo or doc.title
        pecas = motor.montar_pecas(
            doc,
            self.cfg,
            book_id=pedido.book_id,
            velocidade=self.cfg.voz.velocidade,
            raiz=self._raiz,
            livro_inteiro=True,
        )
        render = pecas.render
        total = len(pecas.trilha)
        # Uma varredura so, aqui: dentro do laco o progresso vem dos contadores
        # do proprio worker (ver `_retrato`), que custam zero.
        prontas = sum(1 for etapa in pecas.trilha if render.em_cache(etapa))

        try:
            render.iniciar(0)
            concluiu = self._acompanhar(pedido, render, titulo, prontas, total)
        finally:
            render.fechar()

        if not concluiu:
            return

        self._tirar_da_fila(pedido.book_id)
        if pedido.guardar:
            self._guardar(pedido, doc, titulo)
        self._marcar(
            Andamento(
                titulo=titulo,
                estado="pronto",
                feitas=total,
                total=total,
                falhas=render.falhas,
                na_fila=self._titulos_na_fila(),
            )
        )

    @staticmethod
    def _restante(render: Renderizador, comeco: float, feitas: int, total: int) -> float | None:
        """Segundos que faltam, pelo ritmo DESTA sessao de preparo.

        Nao uso um RTF de tabela porque ele varia com a maquina e com o livro:
        medido no acervo dele, o sintetizador cru da RTF ~0,5 numa frase
        sintetica e ~0,76 nas frases de verdade do mesmo livro. Ritmo observado
        e o unico numero honesto — e "faltam 2 h 40" e uma resposta, enquanto
        uma barra que so anda e uma pergunta.

        `None` nas primeiras frases: a primeira inclui carregar o modelo (~1,5 s
        medidos), e dividir por isso daria uma estimativa absurda logo no
        instante em que ele esta olhando.
        """
        feitas_agora = render.sintetizadas
        gasto = time.monotonic() - comeco
        if feitas_agora < MIN_AMOSTRAS_ETA or gasto <= 0:
            return None
        faltam = total - feitas
        return max(0.0, faltam * gasto / feitas_agora)

    def _acompanhar(
        self, pedido: Pedido, render: Renderizador, titulo: str, prontas: int, total: int
    ) -> bool:
        """Fica de olho ate acabar. `True` se terminou o livro.

        Espera no `em_dia` do renderizador em vez de varrer a trilha daqui: a
        varredura ja acontece uma vez por volta la dentro, e refaze-la de fora
        abriria o indice de todos os capitulos a cada olhada.
        """
        proximo_aviso = 0.0
        comeco = time.monotonic()
        while not self._parar.is_set():
            if render.em_dia.wait(0.25):
                return True
            if pedido.book_id in self._cancelados:
                self._marcar(
                    Andamento(
                        titulo=titulo,
                        estado="parado",
                        na_fila=self._titulos_na_fila(pedido.book_id),
                    )
                )
                return False
            if not self._pode():
                self._esperando(pedido, feitas=self._retrato(render, prontas), total=total)
                return False
            agora = time.monotonic()
            if agora >= proximo_aviso:
                proximo_aviso = agora + INTERVALO_AVISO_S
                feitas = self._retrato(render, prontas)
                self._marcar(
                    Andamento(
                        book_id=pedido.book_id,
                        titulo=titulo,
                        estado=render.estado,
                        feitas=feitas,
                        total=total,
                        falhas=render.falhas,
                        cpu=render.cpu,
                        restante_s=self._restante(render, comeco, feitas, total),
                        na_fila=self._titulos_na_fila(pedido.book_id),
                    )
                )
        return False

    @staticmethod
    def _retrato(render: Renderizador, prontas: int) -> int:
        """Quantas frases ja estao resolvidas, sem tocar no disco.

        `prontas` (o que ja existia quando comecamos) + o que o worker fez +
        o que ele desistiu de fazer. As desistencias entram porque senao um
        livro com uma frase impossivel ficaria em "998 de 999" pra sempre.
        """
        return prontas + render.sintetizadas + render.falhas

    # -- exportar no fim ---------------------------------------------------- #
    def _guardar(self, pedido: Pedido, doc: Document, titulo: str) -> None:
        """Copia os MP3 do livro inteiro pra pasta que a poda nunca toca.

        So faz sentido depois do preparo: antes, metade dos capitulos nao teria
        MP3 nenhum e o "exportar livro inteiro" sairia pela metade **em
        silencio** — a tela nao teria como distinguir "exportou tudo" de
        "exportou o que por acaso ja existia".

        Uma varredura so do cache, fora do laco: `livros_com_mp3` abre um
        manifesto por livro, e chamar por capitulo daria O(capitulos x livros)
        de I/O pra descobrir sempre a mesma pasta.
        """
        from aidiobook.player import export
        from aidiobook.player.audiocache import livros_com_mp3

        pasta = None
        prontos: set[int] = set()
        for item in livros_com_mp3(raiz=self._raiz):
            if item.book_id == pedido.book_id:
                pasta, prontos = item.pasta, set(item.capitulos)
                break
        if pasta is None:
            log.warning("preparei %s e nao achei MP3 nenhum pra guardar", titulo)
            return

        for cap in doc.chapters:
            origem = pasta / f"cap{cap.idx:04d}.mp3"
            if cap.idx not in prontos or not origem.is_file():
                continue
            try:
                export.guardar(
                    origem,
                    book_id=pedido.book_id,
                    titulo_livro=titulo,
                    idx=cap.idx,
                    titulo_capitulo=cap.title,
                )
            except OSError:
                log.exception("nao consegui guardar o capitulo %d", cap.idx)

    def _esperando(self, pedido: Pedido, *, feitas: int = 0, total: int = 0) -> None:
        """Ele abriu um livro: o preparo cede a vez e diz por que.

        Mantem `book_id` preenchido — e o que deixa a tela oferecer "Parar".
        Sem isso, um preparo em espera vira um item que ele nao consegue tirar
        da fila sem fechar o app.

        Preserva o quanto ja foi feito quando o proprio `_acompanhar` nao tem o
        numero (o supervisor chega aqui sem renderizador nenhum): zerar a barra
        a cada volta faria o progresso sumir na tela enquanto ele le.
        """
        with self._lock:
            anterior = self._andamento
            if not feitas and anterior.book_id == pedido.book_id:
                feitas, total = anterior.feitas, anterior.total
        self._marcar(
            Andamento(
                book_id=pedido.book_id,
                titulo=pedido.titulo,
                estado="esperando você fechar o livro",
                feitas=feitas,
                total=total,
                na_fila=self._titulos_na_fila(pedido.book_id),
            )
        )

    def _ocioso(self) -> None:
        """Fila vazia. PRESERVA o resultado do ultimo livro.

        Zerar aqui apagaria a resposta antes de ela chegar na tela: o
        supervisor volta ao topo do laco microssegundos depois de terminar, e
        "pronto" (ou o erro) viraria "parado" antes de qualquer olhada. Foi o
        que aconteceu na primeira versao — o preparo funcionava e a tela nunca
        dizia que tinha acabado.
        """
        with self._lock:
            anterior = self._andamento
            if anterior.estado != "pronto" and not anterior.erro:
                anterior = Andamento(estado="parado")
            self._andamento = replace(anterior, book_id="", na_fila=self._titulos_na_fila())
        self._publicar()

    # -- aviso -------------------------------------------------------------- #
    def _marcar(self, a: Andamento) -> None:
        with self._lock:
            self._andamento = a
        self._publicar()

    def _publicar(self) -> None:
        if self._avisar is None:
            return
        with self._lock:
            retrato = self._andamento
        try:
            self._avisar(retrato)
        except Exception:  # noqa: BLE001 - aviso nunca derruba o preparo
            log.exception("nao consegui avisar o andamento do preparo")
