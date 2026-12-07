"""A fachada que a UI comanda. Comando entra, evento sai.

Esta e a **unica** peca do `ui/` que conhece `player/` e `library/`. A direcao
de dependencia do projeto (`library -> ingest -> tts -> player -> ui`) proibe o
contrario, e e ela que faz o player continuar testavel sem servidor nenhum.

## Por que o runtime CONSULTA o player em vez de o player AVISAR o runtime

O `Player` do M5 nao tem gancho de evento, e nao vai ter: dar a ele um
`EventBus` seria `player` importando `ui`, exatamente a seta proibida. Entao
quem quer saber o que mudou pergunta — uma thread deste modulo le
`player.agora()` num ritmo fixo e publica **so quando muda**.

Isso e melhor do que parece, por dois motivos que so aparecem depois:

1. **O `Agora` ja e o retrato certo.** O M5 escreveu essa dataclass como "tudo
   o que a UI precisa mostrar". Consultando, a UI ganha campo novo de graca
   quando o `Agora` ganha; com push, existiriam dois modelos envelhecendo em
   paralelo.
2. **Ninguem publica na thread do feeder.** Se o player empurrasse o evento, o
   callback do assinante rodaria na thread que alimenta o audio — um assinante
   lento viraria underrun audivel. Consultando, o custo cai numa thread nossa,
   e o pior caso e a UI atrasar, nao o som furar.

`INTERVALO_AGORA_S` e o ritmo dessa consulta. 0,25 s porque a frase mais curta
que o `segmenter` produz ainda dura mais que isso, entao o highlight nunca pula
uma frase inteira; e porque `agora()` so le contadores em memoria — nao toca
disco nem o modelo.

## O progresso e gravado com relogio, nao a cada frase

Um `INSERT` por frase seria uma escrita em SQLite a cada 3-5 s durante 10 h.
Grava-se a cada `INTERVALO_PROGRESSO_S`, **e** nos momentos em que perder a
posicao doi: pausar, parar, trocar de livro e fechar. Uma queda de energia custa
no maximo o intervalo — e o `frase_texto` guardado junto e o resgate de quando
nem o `ord` vale mais (ver `player/position.py`).

## Abrir RETOMA, e so grava quem ouviu (2026-10-25)

Ate aqui o "continuar de onde parou" existia so na tela: abrir um livro montava
o player na frase 0, a tela Leitor destacava a frase salva (num capitulo que
nem estava aberto) e o Tocar comecava do inicio. Pior: o vigia grava a posicao
de 20 em 20 s *tocando ou nao*, e trocar de livro forca uma gravacao — abrir o
livro A, ir ao B e voltar regravava o A **na frase 0**. Foi o que ele viu: o
usuario trocou de livro pra mostrar um defeito e perdeu o lugar.

Agora `abrir_arquivo` posiciona o player no ponto salvo (`ord`, e o texto da
frase via `position.reencontrar` quando o `ord` nao bate mais), e o progresso
so e gravado se, nesta sessao, ele OUVIU alguma coisa ou MUDOU de lugar. Abrir
um livro so pra olhar nao cria nem sobrescreve nada.

## Capitulo lido = a leitura passou pela ultima frase dele

Nao "o seletor saiu dele": pular do capitulo 3 pro 7 pelo seletor nao leu o 3.
O vigia compara a frase audivel de agora com a da volta anterior; se andou
pouco (`SALTO_NATURAL`) e passou pela ultima frase de um capitulo, o capitulo
foi ouvido ate o fim. A ultima frase do livro marca o livro como concluido, e
todos os capitulos lidos tambem (2026-10-30: ele pode marcar na mao o prefacio
que nao quer ouvir, e o livro tem que fechar mesmo assim).

## Frase ouvida = a leitura saiu dela andando (2026-10-30)

Pela mesma corrente do "capitulo lido": so o que tocou em sequencia conta, e a
frase de agora so vira ouvida quando a seguinte comeca (ou quando o livro
acaba). E o grifo da tela Leitor — mostra o que ele pulou. Nao decide "lido", e
marcar um capitulo como lido na mao nao grifa nada: grifo e o que foi OUVIDO.
"""

from __future__ import annotations

import logging
import shutil
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from aidiobook import paths
from aidiobook.library.catalog import Catalogo, Progresso
from aidiobook.settings import (
    LIMITES_GB,
    MODOS_RETOMADA,
    RETOMADA_APOS_S,
    VELOCIDADES,
    Config,
    load_config,
)
from aidiobook.ui.events import EventBus

log = logging.getLogger(__name__)

INTERVALO_AGORA_S = 0.25
INTERVALO_PROGRESSO_S = 20.0
INTERVALO_MEDIDOR_S = 1.0
# O disco enche em horas, nao em segundos — nao ha por que varrer mais que isto.
INTERVALO_PODA_S = 120.0
# Quantas frases a leitura pode andar entre duas voltas do vigia (0,25 s) e
# ainda contar como "ouviu tudo no meio". Uma frase dura segundos; passar de 3
# numa volta so e salto (seletor, clique na frase), e salto nao le capitulo.
SALTO_NATURAL = 3
# Segundos de audio que contam como "ouviu alguma coisa" nesta sessao. Abaixo
# disto e o prebuffer de um play cancelado, nao leitura.
OUVIU_S = 0.5


class Runtime:
    """Dona do player, do catalogo e da config. Sem asyncio: threads e RLock.

    O `asyncio` fica confinado no `ui/server.py` — este modulo e chamado tanto
    de la quanto de teste headless, e nao pode exigir event loop pra existir.
    """

    def __init__(
        self,
        cfg: Config | None = None,
        *,
        catalogo: Catalogo | None = None,
        dispositivo: Any = None,
    ) -> None:
        self.cfg = cfg or load_config()
        self.bus = EventBus()
        self._catalogo = catalogo or Catalogo()
        # Injetavel pro teste: `engine.DispositivoNulo` poe o teste no lugar do
        # callback do PortAudio, do mesmo jeito que no M5.
        self._dispositivo = dispositivo

        self._lock = threading.RLock()
        self._player: Any = None
        self._doc: Any = None
        self._book_id = ""
        # De onde o livro aberto veio. Guardado porque voz e ritmo ficam presos
        # no player no instante em que ele e montado: aplicar um ajuste desses
        # no livro que ele esta ouvindo significa **remontar**, e remontar pede
        # o caminho de volta. O `book_id` sozinho nao serve — o livro pode nao
        # estar no catalogo (`abrir_arquivo` aceita `Path` qualquer pela CLI).
        self._caminho: Path | None = None
        self._ultimo_agora: dict[str, Any] = {}
        self._ultimo_prerender = ""
        self._salvo_em = 0.0
        # Retomada e "ja lido" (ver o topo do modulo). Todos sao do livro ABERTO
        # e voltam ao zero em `_posicionar`.
        self._ord_carregado: int | None = None  # onde o livro abriu
        self._ouvidos_base = 0.0  # `ouvidos_s` salvo das sessoes anteriores
        self._ouvido_inicial = 0.0  # o contador do player quando abriu
        self._retomado = False  # abriu num ponto salvo?
        self._fins: dict[int, int] = {}  # indice da ultima frase -> capitulo
        self._ultimo_capitulo = -1
        self._ouviveis: set[int] = set()  # capitulos com alguma frase na trilha
        self._visto: int | None = None  # frase audivel na volta anterior
        self._ultima_grifada: int | None = None  # indice; o `fim` se repete

        # Onde o livro esta TOCANDO: `None` = neste PC; senao o celular (um
        # `conexao.pareamento.Dispositivo`). Ver "Saida" mais abaixo.
        self._saida: Any = None
        self._remoto_estado = "pausado"
        self._remoto_ord: int | None = None
        self._remoto_em = 0.0
        self._ouvidos_remotos = 0.0
        # Celulares com o canal de eventos aberto agora (id -> quantos). E por
        # onde o `controle` chega la: sem canal, o play do PC nao acharia ninguem.
        self._celulares_ligados: dict[str, int] = {}
        # "Conectar celular" (1.4.0). Nasce sob demanda, como o preparador.
        self._conexao: Any = None
        self._atualizacao: Any = None

        self._parar = threading.Event()
        self._vigia: threading.Thread | None = None
        # A fila do "deixe este livro pronto" (M7). Nasce sob demanda: um app
        # aberto sem nada pra preparar nao paga thread nenhuma.
        self._preparador: Any = None
        self._varredura: threading.Thread | None = None
        self._podando = False
        self._podado_em = 0.0

        import psutil

        from aidiobook.tts.resources import MedidorDeCPU

        self._cpu = MedidorDeCPU()
        # UMA instancia, guardada. `Process.cpu_percent(interval=None)` mede
        # "desde a chamada anterior NESTA instancia" — criar um `Process()` novo
        # a cada leitura devolve 0,0 pra sempre, e 0,0 e justamente o numero que
        # esta tela existe pra desmentir.
        self._proc = psutil.Process()
        self._proc.cpu_percent(interval=None)  # marca o zero da janela
        self._medido_em = 0.0
        self._cpu_proc = 0.0
        self._cpu_proc_em = 0.0

    # -- ciclo de vida ------------------------------------------------------ #
    def __enter__(self) -> Runtime:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.fechar()

    def fechar(self) -> None:
        self._parar.set()
        vigia = self._vigia
        if vigia and vigia.is_alive():
            vigia.join(timeout=2.0)
        # O preparo ANTES do livro: ele pode estar com um `Renderizador` vivo,
        # e fechar o catalogo com uma sintese em voo deixaria o processo de pe
        # depois do X — que e justamente o que o M6 gastou uma rodada pra
        # consertar.
        if self._preparador is not None:
            self._preparador.fechar()
        # O servidor da rede antes do livro: um celular pedindo audio no meio do
        # fechamento acharia um player pela metade.
        if self._conexao is not None:
            self._conexao.fechar()
        self.fechar_livro()
        self._catalogo.fechar()

    # -- biblioteca --------------------------------------------------------- #
    def biblioteca(self, *, busca: str = "", todos: bool = False) -> dict:
        """A grade da tela Biblioteca.

        `todos=False` mostra so `mostrar_classes` do `app.yaml`. Isso nao e
        filtro cosmetico: o acervo real dele tem 545 arquivos e 298 narraveis, e
        mostrar os 545 poe 79 gibis e 72 artbooks na frente do que ele quer
        ouvir. O toggle "mostrar todos" revela o resto **etiquetado** — nada
        some, so fica atras de um clique.
        """
        classes = None if todos else list(self.cfg.app.biblioteca.mostrar_classes)
        livros = self._catalogo.listar(classes)
        alvo = busca.strip().casefold()
        if alvo:
            livros = [b for b in livros if alvo in b.titulo.casefold() or alvo in b.autor.casefold()]
        concluidos = self._catalogo.concluidos()
        andamento = self._catalogo.com_progresso()
        raizes = [Path(r) for r in self.cfg.app.biblioteca.pastas]
        saida = []
        for b in livros:
            d = self._livro_como_dict(b)
            d["concluido"] = b.book_id in concluidos
            d["em_andamento"] = b.book_id in andamento and not d["concluido"]
            d["pasta"] = pasta_na_biblioteca(Path(b.caminho), raizes)
            saida.append(d)
        return {
            "livros": saida,
            "contagem": self._catalogo.contar_por_classe(),
            "total": self._catalogo.total(),
        }

    def continuar(self) -> list[dict]:
        """O card "Continuar: <livro> — cap. N" do topo da Biblioteca."""
        saida = []
        for livro, prog in self._catalogo.continuar():
            item = self._livro_como_dict(livro)
            item["progresso"] = asdict(prog)
            saida.append(item)
        return saida

    def _livro_como_dict(self, livro: Any) -> dict:
        return {
            "book_id": livro.book_id,
            "titulo": livro.titulo or Path(livro.caminho).stem,
            "autor": livro.autor,
            "classe": livro.classe,
            "motivo": livro.motivo,
            "paginas": livro.paginas,
            "ausente": bool(livro.ausente),
            "ext": livro.ext,
        }

    # -- abrir e fechar livro ----------------------------------------------- #
    def abrir(self, book_id: str, *, voz: str = "", velocidade: float | None = None) -> dict:
        """Monta o player de um livro do catalogo. Nao comeca a tocar."""
        livro = self._catalogo.por_id(book_id)
        if livro is None:
            return {"ok": False, "erro": "livro nao esta no catalogo"}
        return self.abrir_arquivo(livro.path, book_id=book_id, voz=voz, velocidade=velocidade)

    def abrir_arquivo(
        self,
        caminho: Path | str,
        *,
        book_id: str = "",
        voz: str = "",
        velocidade: float | None = None,
    ) -> dict:
        from aidiobook.ingest import registry as ingest
        from aidiobook.library.scanner import book_id as calcular_book_id
        from aidiobook.player import engine as motor

        caminho = Path(caminho)
        if not _e_arquivo(caminho):
            return self._falhar(
                f"nao consegui acessar o arquivo: {caminho}. "
                "Se ele esta num HD externo ou numa pasta de rede, confira se esta ligada."
            )

        self.fechar_livro()
        bid = book_id or calcular_book_id(caminho)
        # `self.pronuncias()` e nao `carregar_pronuncias(recurso(...))`: o que
        # ele salvou na tela de Ajustes mora na camada de usuario, e ler so a
        # do programa faz o dicionario dele nao valer nada — sem erro nenhum.
        doc = ingest.abrir(caminho, book_id=bid, pronuncias=self.pronuncias())
        if doc is None or not doc.chapters:
            return self._falhar(
                "nenhum texto extraido. Se este livro e um scan, ele precisa do modulo de OCR."
            )

        player = motor.montar(
            doc,
            self.cfg,
            book_id=bid,
            voz=voz,
            velocidade=velocidade if velocidade is not None else self.cfg.voz.velocidade,
            dispositivo=self._dispositivo,
        )
        if player.trilha.vazia:
            player.fechar()
            return self._falhar("este livro nao tem nada narravel")

        with self._lock:
            self._player, self._doc, self._book_id = player, doc, bid
            self._caminho = caminho
        self._posicionar(player, bid)
        self._iniciar_vigia()
        self.bus.publicar("livro", book_id=bid, titulo=doc.title, capitulos=len(doc.chapters))
        return {"ok": True, "book_id": bid, **self.capitulos()}

    def fechar_livro(self) -> None:
        with self._lock:
            player, self._player, self._doc = self._player, None, None
            self._caminho = None
            saida, self._saida = self._saida, None
        if saida is not None:
            # O celular tocava ESTE livro; com ele fechado, nao ha o que tocar.
            # O aviso faz o celular parar em vez de pedir audio de um livro que
            # nao existe mais aqui.
            self._publicar_saida()
        if player is None:
            return
        self._salvar_progresso(player, forcar=True)
        player.fechar()

    def _posicionar(self, player: Any, bid: str) -> None:
        """Poe o player recem-montado onde ele parou. Nao toca.

        Pelo `ord` salvo; se a frase naquele `ord` nao e mais a mesma (o parser
        mudou, ou `pular_legendas`), pelo TEXTO via `reencontrar` — o resgate
        que o `position.py` documentava e ninguem chamava. Sem nada que bata, o
        vizinho mais proximo do `ord`: perder uma frase e melhor que perder o
        livro.
        """
        from aidiobook.player.position import reencontrar

        trilha = player.trilha
        ultima_de: dict[int, int] = {}
        for i, etapa in enumerate(trilha):
            ultima_de[etapa.capitulo] = i
        self._fins = {i: cap for cap, i in ultima_de.items()}
        self._ultimo_capitulo = trilha[len(trilha) - 1].capitulo if not trilha.vazia else -1
        self._ouviveis = set(ultima_de)
        self._visto = None
        self._ultima_grifada = None

        p = self._catalogo.progresso(bid)
        self._ouvidos_base = p.ouvidos_s if p else 0.0
        self._ouvidos_remotos = 0.0
        self._retomado = False
        indice = 0
        if p is not None and not trilha.vazia:
            perto = trilha.indice_mais_proximo(p.frase_ord)
            achado = reencontrar(trilha, p.frase_texto, perto_de=perto) if p.frase_texto else None
            indice = achado if achado is not None else perto
            player.ir_para_ord(trilha[indice].ord)
            self._retomado = True
        self._ord_carregado = trilha[indice].ord if not trilha.vazia else None
        self._ouvido_inicial = player.agora().segundos_ouvidos

    # -- o que a tela Leitor mostra ----------------------------------------- #
    def leitura(self) -> dict:
        """Onde ele esta e o que ja leu — o que a tela Leitor pinta ao abrir.

        `capitulo` e `ord` sao a posicao ATUAL do player (que, recem-aberto, e
        o ponto salvo). A tela abre ESTE capitulo e destaca ESTA frase; antes
        ela abria sempre o capitulo 1 e tentava destacar uma frase de outro
        capitulo, que simplesmente nao acendia.
        """
        with self._lock:
            player, bid = self._player, self._book_id
        if player is None:
            return {"livro_aberto": False}
        a = player.agora()
        return {
            "livro_aberto": True,
            "book_id": bid,
            "ord": a.pos.sentence_ord,
            "capitulo": a.capitulo,
            "retomado": self._retomado,
            "capitulos_lidos": sorted(self._catalogo.capitulos_lidos(bid)),
            "concluido": bid in self._catalogo.concluidos(),
            "total_capitulos": len(self._ouviveis),
            "ouvidas": [list(x) for x in self._catalogo.ouvidas(bid)],
        }

    def recomecar_do_zero(self) -> dict:
        """O botao "Recomecar do zero" do livro aberto.

        Esquece posicao, capitulos lidos e o "concluido" (ver
        `Catalogo.recomecar`, que explica por que os marcadores ficam), para o
        audio e volta o player pra primeira frase. Nao toca: quem decide quando
        recomecar a ouvir e ele.
        """
        with self._lock:
            player, bid = self._player, self._book_id
        if player is None or not bid:
            return self._falhar("nenhum livro aberto")
        self._catalogo.recomecar(bid)
        if player.agora().estado.value in ("tocando", "carregando", "pulando", "pausado"):
            player.parar()
        primeiro = player.trilha[0].ord
        player.ir_para_ord(primeiro)
        self._ord_carregado = primeiro
        self._ouvidos_base = 0.0
        self._ouvido_inicial = player.agora().segundos_ouvidos
        self._retomado = False
        self._visto = None
        self._ultima_grifada = None
        self._publicar_leitura()
        self._publicar_agora(forcar=True)
        return {"ok": True, **self.leitura()}

    def marcar_lido(self, pedido: dict) -> dict:
        """Os botoes "Marcar capitulo/livro como lido" e o "Desfazer" deles.

        So o livro ABERTO, pelo mesmo motivo do `recomecar_do_zero`. Formas:

        - `{"capitulo": idx, "lido": bool}` — um capitulo. Desmarcar tira
          tambem o "concluido": o livro nao esta lido com um capitulo por ler;
        - `{"livro": bool}` — marcar marca todos os capitulos; desmarcar
          esquece tudo que foi lido (o "Desfazer" existe pra quem errou);
        - `{"restaurar": {"capitulos_lidos": [...], "concluido": bool}}` — a
          foto que a tela tirou antes, pra desfazer exatamente.

        Nenhuma delas mexe no grifo: grifo e o que foi OUVIDO (topo do modulo).
        """
        with self._lock:
            player, bid = self._player, self._book_id
        if player is None or not bid:
            return self._falhar("nenhum livro aberto")
        cat = self._catalogo
        if "restaurar" in pedido:
            foto = pedido["restaurar"] or {}
            cat.restaurar_lidos(
                bid, [int(c) for c in foto.get("capitulos_lidos", [])], bool(foto.get("concluido"))
            )
        elif "capitulo" in pedido:
            idx = int(pedido["capitulo"])
            if idx not in self._ouviveis:
                return self._falhar("este capitulo nao tem nada para ouvir")
            if pedido.get("lido", True):
                cat.marcar_capitulo_lido(bid, idx)
                self._conferir_concluido(bid)
            else:
                cat.desmarcar_capitulo_lido(bid, idx)
                cat.desmarcar_concluido(bid)
        elif "livro" in pedido:
            if pedido["livro"]:
                for idx in self._ouviveis:
                    cat.marcar_capitulo_lido(bid, idx)
                cat.marcar_concluido(bid)
            else:
                cat.restaurar_lidos(bid, (), concluido=False)
        else:
            return self._falhar("pedido sem capitulo nem livro")
        self._publicar_leitura()
        return {"ok": True, **self.leitura()}

    def _conferir_concluido(self, bid: str) -> bool:
        """Todos os capitulos ouviveis lidos -> livro concluido. `True` se mudou."""
        if self._ouviveis and self._ouviveis <= self._catalogo.capitulos_lidos(bid):
            return self._catalogo.marcar_concluido(bid)
        return False

    def _acompanhar_leitura(self, player: Any) -> None:
        """Marca capitulo lido e livro concluido. Chamado pelo vigia.

        Ver "Capitulo lido" no topo do modulo. So conta o que foi OUVIDO:
        estado `tocando` (ou `fim`, que e o livro acabando de tocar). Qualquer
        outro estado quebra a corrente — um salto seguido de play nao pode
        parecer leitura continua. Pausar nao quebra: pausar e voltar continua
        sendo a mesma leitura.
        """
        a = player.agora()
        self._contar_leitura(player, a.indice, a.estado.value)

    def _contar_leitura(self, player: Any, i: int, estado: str) -> None:
        """A regra do `_acompanhar_leitura`, pra quem nao e o player daqui.

        Separada porque o celular tambem ouve: quando o audio esta la, a
        posicao chega pelo `posicao_remota` e nao pelo `player.agora()` — e o
        que conta como "lido" tem que ser a MESMA regra nos dois lugares.
        """
        if estado not in ("tocando", "fim"):
            if estado != "pausado":
                self._visto = None
            return
        anterior = self._visto
        # `fim` so conta como CONTINUACAO de quem estava tocando. Sozinho ele e
        # so o player parado na ultima frase — e contar isso remarcava o livro
        # como lido a cada volta do vigia logo depois do "Recomecar do zero".
        if estado == "fim" and anterior is None:
            return
        self._visto = i
        natural = anterior is not None and 0 <= i - anterior <= SALTO_NATURAL
        passou = range(anterior, i + 1) if natural else range(i, i + 1)
        if natural:
            # A frase de agora ainda toca; no `fim`, a ultima tocou inteira.
            self._grifar(player, range(anterior, i + 1 if estado == "fim" else i))
        mudou = False
        for k in passou:
            cap = self._fins.get(k)
            if cap is None:
                continue
            mudou |= self._catalogo.marcar_capitulo_lido(self._book_id, cap)
            if cap == self._ultimo_capitulo:
                mudou |= self._catalogo.marcar_concluido(self._book_id)
        if mudou:
            self._conferir_concluido(self._book_id)
            self._publicar_leitura()

    def _grifar(self, player: Any, terminou: range) -> None:
        """Grava como ouvidas as frases `terminou` (indices) e avisa a tela."""
        # O `fim` se repete a cada volta do vigia com a mesma ultima frase.
        if len(terminou) == 1 and terminou[0] == self._ultima_grifada:
            return
        if not terminou:
            return
        trilha = player.trilha
        de, ate = trilha[terminou[0]].ord, trilha[terminou[-1]].ord
        self._ultima_grifada = terminou[-1]
        self._catalogo.marcar_ouvidas(self._book_id, de, ate)
        self.bus.publicar("ouvidas", book_id=self._book_id, de=de, ate=ate)

    def _publicar_leitura(self) -> None:
        d = self.leitura()
        if d.get("livro_aberto"):
            self.bus.publicar(
                "leitura",
                book_id=d["book_id"],
                capitulos_lidos=d["capitulos_lidos"],
                concluido=d["concluido"],
                total_capitulos=d["total_capitulos"],
                ouvidas=d["ouvidas"],
            )

    @property
    def conexao(self) -> Any:
        """O "Conectar celular". Criado na primeira consulta, nunca no import:
        quem nao liga a opcao nao carrega nem o `cryptography`."""
        with self._lock:
            if self._conexao is None:
                from aidiobook.conexao.servidor import Conexao

                self._conexao = Conexao(self)
            return self._conexao

    @property
    def atualizacao(self) -> Any:
        """O "Verificar atualizacoes" (1.5.0). Criado na primeira consulta."""
        with self._lock:
            if self._atualizacao is None:
                from aidiobook.atualizacao import Atualizacao

                self._atualizacao = Atualizacao(self)
            return self._atualizacao

    # -- saida: PC ou celular (1.4.0) --------------------------------------- #
    #
    # "Ouvindo em <celular>" / "Ouvir aqui", como no Spotify. Quem NARRA e
    # sempre este PC; o que muda e quem TOCA:
    #
    # - saida no PC: o player daqui toca, como sempre;
    # - saida no celular: o player daqui fica parado, so marcando a posicao, e
    #   o celular pede o audio frase a frase (`audio_remoto`). O pre-render
    #   continua correndo na frente, guiado pela posicao que o celular informa.
    #
    # O celular puxa, em vez do PC empurrar, por dois motivos: ele toca com a
    # tela bloqueada e com o Wi-Fi oscilando, e so ele sabe quanto ja tem
    # guardado; e cada frase continua indo pro MESMO cache de audio, entao
    # voltar a ouvir no PC nao narra nada de novo.
    def saida(self) -> dict:
        with self._lock:
            disp = self._saida
        if disp is None:
            return {"id": "", "nome": "", "no_pc": True}
        return {"id": disp.id, "nome": disp.nome, "no_pc": False}

    def _publicar_saida(self) -> None:
        self.bus.publicar("saida", **self.saida())

    def celular_conectou(self, id_: str) -> None:
        with self._lock:
            self._celulares_ligados[id_] = self._celulares_ligados.get(id_, 0) + 1

    def celular_desconectou(self, id_: str) -> None:
        with self._lock:
            n = self._celulares_ligados.get(id_, 0) - 1
            if n > 0:
                self._celulares_ligados[id_] = n
            else:
                self._celulares_ligados.pop(id_, None)

    def celular_conectado(self, id_: str) -> bool:
        with self._lock:
            return self._celulares_ligados.get(id_, 0) > 0

    def ouve_neste(self, disp: Any) -> bool:
        with self._lock:
            return self._saida is not None and disp is not None and self._saida.id == disp.id

    def ouvir_no_celular(self, disp: Any) -> dict:
        """O celular pediu "Ouvir aqui". O PC para e passa a posicao pra ele."""
        with self._lock:
            player = self._player
        if player is None:
            return {"ok": False, "erro": "nenhum livro aberto no PC"}
        a = player.agora()
        tocava = a.estado.value in ("tocando", "carregando", "pulando")
        ord_ = a.pos.sentence_ord
        if self._saida is None:
            self._salvar_progresso(player, forcar=True)
            # `parar` solta a placa de som; `ir_para_ord` parado so move o
            # cursor (licao 42) — o player vira um marcador de posicao.
            player.parar()
            player.ir_para_ord(ord_)
        else:
            ord_ = self._remoto_ord if self._remoto_ord is not None else ord_
            tocava = self._remoto_estado == "tocando"
        with self._lock:
            self._saida = disp
            self._remoto_ord = ord_
            self._remoto_estado = "tocando" if tocava else "pausado"
            self._remoto_em = time.monotonic()
            self._visto = None
        log.info("audio passou para o celular %s (frase %s)", disp.nome, ord_)
        self._publicar_saida()
        self._publicar_agora(forcar=True)
        return {"ok": True, "ord": ord_, "tocando": tocava, "velocidade": player.velocidade}

    def ouvir_aqui(self) -> dict:
        """O "Ouvir aqui" do PC: o audio volta pra este PC, do ponto do celular."""
        with self._lock:
            player, disp = self._player, self._saida
            self._saida = None
            ord_, tocava = self._remoto_ord, self._remoto_estado == "tocando"
            self._visto = None
        if disp is None:
            return {"ok": True}
        log.info("audio voltou para o PC (frase %s)", ord_)
        # Antes de tocar: o celular tem que parar de tocar ANTES de o PC
        # comecar, senao os dois falam a mesma frase por um instante.
        self._publicar_saida()
        if player is not None and ord_ is not None:
            player.ir_para_ord(ord_)
            if tocava:
                player.tocar(de_ord=ord_)
        self._publicar_agora(forcar=True)
        return {"ok": True}

    def soltar_celular(self, id_: str) -> None:
        """Celular removido/desligado com o audio nele: volta pro PC, PAUSADO.

        Pausado de proposito: tocar sozinho no PC porque alguem desligou a
        opcao seria o app falando alto numa sala de onde ele talvez tenha
        saido com o fone.
        """
        with self._lock:
            if self._saida is None or self._saida.id != id_:
                return
            self._saida = None
            self._visto = None
        self._publicar_saida()
        self._publicar_agora(forcar=True)

    def posicao_remota(self, disp: Any, ord_: int, tocando: bool) -> dict:
        """O celular conta onde esta. Vale como se o player daqui tivesse tocado.

        A posicao gravada, o "Continuar", o grifo do que foi ouvido e o
        capitulo lido seguem a mesma regra do player do PC (`_contar_leitura`).
        """
        with self._lock:
            player = self._player
        if player is None or not self.ouve_neste(disp):
            return {"ok": False, "erro": "o audio nao esta neste celular", "saida": self.saida()}
        trilha = player.trilha
        i = trilha.indice_mais_proximo(int(ord_))
        agora = time.monotonic()
        with self._lock:
            if tocando and self._remoto_estado == "tocando":
                # Teto por relato: um celular que sumiu 10 min e voltou nao
                # pode somar 10 min de "ouvidos" que ninguem ouviu.
                self._ouvidos_remotos += min(agora - self._remoto_em, 15.0)
            self._remoto_em = agora
            self._remoto_ord = trilha[i].ord
            self._remoto_estado = "tocando" if tocando else "pausado"
        player.ir_para_ord(trilha[i].ord)
        self._contar_leitura(player, i, "tocando" if tocando else "pausado")
        self._publicar_agora()
        self._salvar_progresso(player)
        return {"ok": True}

    def trilha_resumo(self) -> dict:
        """A ordem de leitura do livro aberto: `ord` e capitulo de cada frase.

        E o que o celular precisa pra saber qual frase pedir depois desta, sem
        uma ida e volta por frase. Dois vetores paralelos e nao uma lista de
        objetos: um livro de 24 mil frases vira ~200 KB em vez de ~1 MB.
        """
        with self._lock:
            player, bid = self._player, self._book_id
        if player is None:
            return {"livro_aberto": False}
        trilha = player.trilha
        return {
            "livro_aberto": True,
            "book_id": bid,
            "ords": [e.ord for e in trilha],
            "capitulos": [e.capitulo for e in trilha],
            "sample_rate": player.sample_rate,
            "velocidade": player.velocidade,
        }

    def audio_remoto(self, disp: Any, ord_: int) -> tuple[bytes, dict] | dict:
        """O WAV de uma frase (com a pausa que vem depois dela), pro celular.

        Bloqueia ate a frase existir: do cache e instantaneo, sintetizando leva
        o tempo de uma frase. O celular pede algumas na frente justamente pra
        que essa espera nunca seja ouvida.
        """
        import numpy as np

        from aidiobook.tts.base import TTSIndisponivel, silencio

        with self._lock:
            player = self._player
        if player is None or not self.ouve_neste(disp):
            return {"ok": False, "erro": "o audio nao esta neste celular", "saida": self.saida()}
        trilha = player.trilha
        i = trilha.indice_de_ord(int(ord_))
        if i is None:
            return {"ok": False, "erro": "frase inexistente neste livro"}
        etapa = trilha[i]
        render = player.prerender
        render.iniciar(i)
        render.acompanhar(i)
        try:
            audio = render.obter(etapa, urgente=True)
        except TTSIndisponivel as exc:
            return self._falhar(f"o PC nao consegue narrar: {exc}")
        if audio is None:
            audio = np.zeros(0, dtype=np.float32)
        audio = np.concatenate([audio, silencio(etapa.pausa_ms, player.sample_rate)])
        proximo = trilha[i + 1].ord if i + 1 < len(trilha) else None
        return _wav(audio, player.sample_rate), {
            "ord": etapa.ord,
            "capitulo": etapa.capitulo,
            "proximo": proximo,
        }

    def capitulos(self) -> dict:
        with self._lock:
            player, doc = self._player, self._doc
        if player is None or doc is None:
            return {"capitulos": []}

        # O `ord` da primeira frase FALAVEL de cada capitulo, numa passada.
        #
        # ⚠️ Nao use `trilha.inicio_do_capitulo()` aqui: ele devolve o **indice
        # na trilha**, nao o `ord`. Os dois sao inteiros pequenos e parecidos
        # (indice 3 / ord 6 no PROLOGO do Capelino), entao trocar um pelo outro
        # nao levanta erro nenhum — o `ir_para` recebe o indice, trata como ord,
        # e `indice_mais_proximo` leva a leitura pra uma frase vizinha
        # plausivel, no capitulo errado, em silencio. Que a UI mande `ord` e
        # deliberado: `ord` e o endereco que o cache de audio, o progresso e o
        # destaque ja usam (item 15 do CLAUDE.md); indice depende da trilha
        # montada agora e muda se `pular_legendas` mudar.
        primeiro_ord: dict[int, int] = {}
        for etapa in player.trilha:
            primeiro_ord.setdefault(etapa.capitulo, etapa.ord)
        lidos = self._catalogo.capitulos_lidos(self._book_id) if self._book_id else set()

        return {
            "capitulos": [
                {
                    "idx": cap.idx,
                    "humano": cap.idx + 1,
                    "titulo": cap.title,
                    "inicio_ord": primeiro_ord.get(cap.idx),
                    "lido": cap.idx in lidos,
                }
                for cap in doc.chapters
            ]
        }

    def texto_do_capitulo(self, idx: int) -> dict:
        """As frases de um capitulo, com o `ord` de cada uma.

        O `ord` e o que liga o texto na tela ao evento de highlight: a UI nao
        precisa adivinhar qual `<span>` acender, ela procura pelo `ord` que
        chegou. E o mesmo endereco que o cache de audio usa (item 15).
        """
        with self._lock:
            player = self._player
        if player is None:
            return {"frases": []}
        etapas = player.trilha.do_capitulo(idx)
        return {
            "idx": idx,
            "frases": [
                {"ord": e.frase.ord, "texto": e.frase.text, "idioma": e.frase.lang} for e in etapas
            ],
        }

    # -- ajustes ------------------------------------------------------------ #
    #
    # Tres campos com tres momentos de efeito diferentes, e a UI **tem que
    # dizer qual e qual**. Pra ele, "mudei e nao aconteceu nada" e
    # indistinguivel de "o app esta quebrado":
    #
    # - `agora`      — acessibilidade e velocidade: valem no mesmo segundo.
    # - `proximo`    — voz e pausas: o audio ja sintetizado nao muda, entao so
    #                  valem no proximo livro aberto (trocar a voz agora
    #                  invalidaria o cache do livro inteiro).
    # - `reiniciar`  — nada hoje; o campo existe pro M9 nao ter que inventar.
    APLICACAO = {
        "acessibilidade": "agora",
        "velocidade": "agora",
        # "remonta" e nao "proximo": salvar reabre o livro aberto no mesmo
        # ponto (ver `_remontar_se_precisar`), entao "vale no proximo livro"
        # virou mentira — e era a mentira que o fazia pausar, retomar e
        # trocar de capitulo esperando a voz mudar.
        "retomada": "agora",
        "voz": "remonta",
        "leitor": "remonta",
        # Pastas nao valem "no proximo livro": valem na proxima VARREDURA, que
        # e um botao ali do lado. Reaproveitar o rotulo errado mandaria ele
        # esperar por uma coisa que nunca ia acontecer sozinha.
        "biblioteca": "varredura",
    }

    def ajustes(self) -> dict:
        """O que a tela de Ajustes mostra: valores atuais + opcoes possiveis."""
        voz, app = self.cfg.voz, self.cfg.app
        return {
            "acessibilidade": app.acessibilidade.model_dump(),
            "leitor": app.leitor.model_dump(),
            "retomada": app.retomada.model_dump(),
            "modos_retomada": list(MODOS_RETOMADA),
            "retomada_apos_s": list(RETOMADA_APOS_S),
            "biblioteca": {
                "pastas": list(app.biblioteca.pastas),
                "mostrar_classes": list(app.biblioteca.mostrar_classes),
            },
            "velocidade": voz.velocidade,
            "velocidades": list(VELOCIDADES),
            "por_idioma": {k: v.model_dump() for k, v in voz.por_idioma.items()},
            # `catalogo_de` e a lista que passou no bake-off do M1, nao o que ha
            # em models/tts: voz reprovada nao chega ate ele (restricao no. 6).
            "catalogo": {
                idioma: [v.model_dump() for v in voz.catalogo_de(idioma)]
                for idioma in voz.por_idioma
            },
            "pronuncias": self._pronuncias_como_lista(),
            "quando_aplica": dict(self.APLICACAO),
        }

    def salvar_ajustes(self, patch: dict) -> dict:
        """Grava na camada de usuario e recarrega. `patch` = {arquivo: {...}}.

        Recarrega a config inteira em vez de remendar o objeto em memoria: o
        `load_config` e quem sabe fundir as duas camadas e validar no pydantic,
        e duplicar essa regra aqui daria duas verdades sobre o que esta valendo.
        """
        from aidiobook.settings import gravar_config_usuario

        escritos = []
        try:
            for arquivo, dados in patch.items():
                if arquivo not in ("app.yaml", "voice.yaml", "performance.yaml"):
                    return self._falhar(f"arquivo de config desconhecido: {arquivo!r}")
                escritos.append(str(gravar_config_usuario(arquivo, dados)))
            self.cfg = load_config()
        except Exception as exc:  # noqa: BLE001 - disco cheio, permissao, YAML
            log.exception("nao consegui gravar os ajustes")
            return self._falhar(f"nao consegui salvar: {exc}")

        # Velocidade vale AGORA: o M5 troca em runtime sem reabrir o stream.
        with self._lock:
            player = self._player
        if player is not None:
            try:
                player.mudar_velocidade(self.cfg.voz.velocidade)
            except Exception:  # noqa: BLE001 - ajuste nao derruba a leitura
                log.exception("velocidade nova nao aplicou no player aberto")
            # A politica de retomada tambem vale AGORA, e de proposito NAO
            # remonta: ela so e lida no instante do `retomar()`. Sem este
            # empurrao o player vivo ficaria com a politica de quando o livro
            # abriu, e a tela diria que salvou — a licao 49 outra vez.
            try:
                player.ajustar_retomada(self.cfg.app.retomada)
            except Exception:  # noqa: BLE001
                log.exception("retomada nova nao aplicou no player aberto")

        remontou = self._remontar_se_precisar(patch)
        self.bus.publicar("ajustes", **self.ajustes())
        return {"ok": True, "escritos": escritos, "remontou": remontou}

    # Ajuste que fica preso no player no instante em que o livro abre: a **voz**
    # (o `Sintetizador` nasce com ela, e o cache de audio e chaveado por ela) e o
    # **ritmo** (a `Trilha` nasce com o silencio de cada frase ja calculado).
    # Gravar o YAML nao mexe em objeto ja construido.
    _REMONTA_APP = frozenset({"leitor"})
    _REMONTA_VOZ = frozenset({"por_idioma", "catalogo"})

    def _precisa_remontar(self, patch: dict) -> bool:
        return any(
            (arquivo == "app.yaml" and self._REMONTA_APP & set(dados or ()))
            or (arquivo == "voice.yaml" and self._REMONTA_VOZ & set(dados or ()))
            for arquivo, dados in patch.items()
        )

    def _remontar_se_precisar(self, patch: dict) -> bool:
        """Reabre o livro aberto, no mesmo ponto, pro ajuste valer JA.

        A tela dizia "vale no proximo livro que voce abrir", e era verdade — mas
        com um livro aberto isso le como "troque de livro". Ele mudou a voz e as
        pausas, salvou, pausou, retomou, trocou de capitulo, e nada mudou:
        nenhuma dessas acoes remonta a `Trilha` nem o `Sintetizador`. Esperar
        que ele deduza "preciso voltar na Biblioteca e clicar no mesmo livro" e
        esperar demais de uma tela que ja tinha dito o que ia acontecer.

        Reabrir e a operacao que a UI ja usa e que os testes ja exercitam, em
        vez de um segundo caminho que troca voz e silencio no player vivo — dois
        jeitos de aplicar o mesmo ajuste divergiriam, e divergiriam no ouvido.
        """
        if not self._precisa_remontar(patch):
            return False

        with self._lock:
            player, caminho, bid = self._player, self._caminho, self._book_id
        if player is None or caminho is None:
            return False

        try:
            antes = player.agora()
            # `LOADING` conta como tocando: remontar durante a sintese da
            # primeira frase tem que voltar tocando, senao o play que ele acabou
            # de dar se perde em silencio.
            tocava = antes.estado.value in ("tocando", "carregando")
            ord_ = antes.pos.sentence_ord

            r = self.abrir_arquivo(caminho, book_id=bid)
            if r.get("ok") is not True:
                return False
            with self._lock:
                novo = self._player
            if novo is None:
                return False
            # `ord` e nao indice: a trilha nova pode ter outro tamanho, porque
            # `pular_legendas` e um dos ajustes que chegam aqui (item 28).
            novo.ir_para_ord(ord_)
            if tocava:
                novo.tocar()
        except Exception:  # noqa: BLE001 - ajuste nunca derruba a leitura
            log.exception("nao consegui reaplicar o ajuste no livro aberto")
            return False
        return True

    def pronuncias(self) -> tuple[tuple[str, str], ...]:
        """O dicionario de pronuncia que vale AGORA. Ponto unico de leitura.

        Diferente dos tres YAMLs de config, `pronuncias.yaml` nao tem merge de
        camadas: o arquivo do usuario **substitui** o do programa por inteiro.
        E deliberado, e a alternativa e pior — fundindo, ele nunca conseguiria
        **apagar** um exemplo que veio no instalador (tirar "Watson" da tela,
        salvar, e ver "Watson" voltar), e apagar e metade do uso: ele erra a
        grafia, ouve o resultado, e tira.

        Isso funciona porque a tela grava a **lista inteira** que esta na tela,
        nao um delta — o que ele ve e o que fica no arquivo.

        ⚠️ Ler direto de `recurso(pronuncias_arquivo)` (so a camada do programa)
        e o bug que ja aconteceu aqui: gravava-se num arquivo e lia-se de outro,
        entao salvar nao fazia efeito nenhum e nada avisava.
        """
        from aidiobook.ingest.normalize import carregar_pronuncias
        from aidiobook.paths import dir_config_usuario, recurso

        dele = dir_config_usuario() / "pronuncias.yaml"
        if dele.is_file():
            return carregar_pronuncias(str(dele))
        return carregar_pronuncias(str(recurso(self.cfg.voz.pronuncias_arquivo)))

    def _pronuncias_como_lista(self) -> list[dict]:
        return [{"palavra": p, "fala": f} for p, f in self.pronuncias()]

    def desempenho(self) -> dict:
        """O `performance.yaml` como a tela Desempenho o mostra.

        Espelha 1:1 e **explica**: cada campo vem com o texto do que ele faz e
        com o intervalo aceitavel. A tela existe porque "nao pode pesar" e a
        restricao que mais importa pra ele — e uma promessa que ele nao pode
        conferir vale zero.
        """
        from aidiobook.tts.resources import descricao_do_ambiente

        d = self.cfg.desempenho
        return {
            **d.model_dump(),
            "ambiente": descricao_do_ambiente(d.inferencia.provider, d.inferencia.threads),
            "nucleos": self.medidor()["nucleos"],
        }

    # -- exportar ----------------------------------------------------------- #
    #
    # No M6 a tela Exportar NAO exporta nada novo: ela mostra o que a **camada
    # B** ja produziu sozinha. O pre-render do M4/M5 fecha um `cap0000.mp3` a
    # cada capitulo terminado — 48 kbps mono, sem ffmpeg —, entao "exportar um
    # capitulo ja ouvido" e custo zero: o arquivo existe.
    #
    # O que fica pro M7 e o que custa: exportar capitulo AINDA NAO ouvido (tem
    # que sintetizar), livro inteiro, e a fila com progresso. Prometer isso
    # aqui seria um botao que congela por duas horas.
    def exportaveis(self) -> dict:
        """Tudo que ja tem MP3 no disco — **funcione ou nao a biblioteca dele**.

        Esta e a unica tela que tem que continuar util com o HD externo/pasta de
        rede fora do ar, e a razao e o proprio proposito dela: o MP3 existe pra
        sobreviver ao sumico da fonte. Exigir o livro aberto pra listar o MP3
        dele inverteria a coisa — foi assim que nasceu, e estava errado.

        O livro aberto vem primeiro e com os titulos de capitulo de verdade
        (esses so existem com o texto parseado). Os demais saem do cache, com
        "Capitulo N" — o titulo do livro ainda vem do catalogo, que e local.
        """
        from aidiobook.player import export
        from aidiobook.player.audiocache import livros_com_mp3

        with self._lock:
            player, doc = self._player, self._doc
        aberto = self._book_id if player is not None else ""

        # Uma leitura so: `export.listar()` abre um JSON por livro guardado, e
        # chamar isso por capitulo daria O(capitulos x livros) de I/O.
        ja_guardados = {lv.book_id: set(lv.capitulos) for lv in export.listar()}

        titulos_de_capitulo: dict[int, str] = {}
        if doc is not None:
            titulos_de_capitulo = {c.idx: c.title for c in doc.chapters}

        livros = []
        for item in livros_com_mp3():
            do_catalogo = self._catalogo.por_id(item.book_id)
            capitulos = []
            for idx in item.capitulos:
                mp3 = item.pasta / f"cap{idx:04d}.mp3"
                capitulos.append(
                    {
                        "idx": idx,
                        "humano": idx + 1,
                        "titulo": titulos_de_capitulo.get(idx, "") if item.book_id == aberto else "",
                        "mb": round(mp3.stat().st_size / 1024 / 1024, 1),
                        # Explicito, nunca inferido de `mb > 0`: um arquivo
                        # pequeno arredonda pra 0.0 MB e "pronto" viraria
                        # False sem ninguem perceber.
                        "pronto": True,
                        "guardado": idx in ja_guardados.get(item.book_id, ()),
                    }
                )
            livros.append(
                {
                    "book_id": item.book_id,
                    # Sem catalogo (livro removido do acervo, ou cache de um
                    # arquivo solto) sobra o `book_id` encurtado. Nao e bonito,
                    # mas dois livros nessa situacao ficam DISTINGUIVEIS — um
                    # rotulo generico repetido nao deixa nem apagar o certo.
                    "titulo": (do_catalogo.titulo if do_catalogo else "")
                    or f"Livro fora do catálogo ({item.book_id[:8]})",
                    "aberto": item.book_id == aberto,
                    "voz": item.perfil,
                    "pasta": str(item.pasta),
                    "capitulos": capitulos,
                }
            )

        # O que ele esta ouvindo agora primeiro; o resto por titulo.
        livros.sort(key=lambda x: (not x["aberto"], x["titulo"].casefold()))

        # Do livro ABERTO tambem interessa o que ainda NAO tem MP3 — e a unica
        # forma de a tela dizer "ouça este capítulo primeiro" em vez de omiti-lo.
        if aberto and doc is not None:
            for lv in livros:
                if not lv["aberto"]:
                    continue
                prontos = {c["idx"] for c in lv["capitulos"]}
                faltando = [
                    {
                        "idx": c.idx,
                        "humano": c.idx + 1,
                        "titulo": c.title,
                        "mb": 0.0,
                        "pronto": False,
                        "guardado": False,
                    }
                    for c in doc.chapters
                    if c.idx not in prontos
                ]
                lv["capitulos"] = sorted(lv["capitulos"] + faltando, key=lambda c: c["idx"])

        return {"livros": livros, "livro_aberto": bool(aberto)}

    # -- preparar (M7) ------------------------------------------------------ #
    #
    # "Preparar" = sintetizar o livro inteiro antes de ouvir, pra que a leitura
    # seja so ler do disco. O motor e `player/preparo.py`; aqui fica so a parte
    # que depende do app: qual livro, quando pode trabalhar, e como o numero
    # chega na tela.
    def _preparo(self) -> Any:
        from aidiobook.player.preparo import Preparador

        with self._lock:
            if self._preparador is None:
                self._preparador = Preparador(
                    self.cfg,
                    # Livro aberto = `Renderizador` vivo. Dois sintetizadores
                    # ao mesmo tempo sao duas sessoes ONNX, o dobro dos nucleos
                    # que `inferencia.threads` promete (restricao no. 2).
                    pode_trabalhar=lambda: self._player is None,
                    pronuncias=self.pronuncias,
                    avisar=lambda a: self.bus.publicar("preparo", **a.como_dict()),
                )
            return self._preparador

    def preparar(self, book_id: str, *, guardar: bool = False) -> dict:
        """Poe um livro do catalogo na fila de preparo."""
        from aidiobook.player.preparo import Pedido

        livro = self._catalogo.por_id(book_id)
        if livro is None:
            return self._falhar("livro nao esta no catalogo")
        caminho = Path(livro.path)
        if not _e_arquivo(caminho):
            return self._falhar(
                f"nao consegui acessar o arquivo: {caminho}. "
                "Se ele esta num HD externo ou numa pasta de rede, confira se esta ligada."
            )
        return self._preparo().enfileirar(
            Pedido(
                book_id=book_id,
                caminho=caminho,
                titulo=livro.titulo or caminho.stem,
                guardar=guardar,
            )
        )

    def cancelar_preparo(self, book_id: str) -> dict:
        if self._preparador is None:
            return {"ok": True}
        return self._preparador.cancelar(book_id)

    def andamento_preparo(self) -> dict:
        """O retrato da fila. Vale com a fila vazia — e ai que a tela comeca."""
        from aidiobook.player.preparo import Andamento

        if self._preparador is None:
            return Andamento().como_dict()
        return self._preparador.andamento()

    def mp3_do_capitulo(self, book_id: str, idx: int) -> Path | None:
        """Caminho do MP3 de um capitulo, ou `None`. Nunca aceita caminho.

        `book_id` tem que ser 64 hexadecimais e `idx` um inteiro; o caminho e
        **montado** a partir da raiz do cache, nunca recebido. E o que impede
        este endpoint — o unico que devolve arquivo do disco — de virar "baixe
        qualquer arquivo" (item 27 do CLAUDE.md).
        """
        from aidiobook.player import export
        from aidiobook.player.audiocache import livros_com_mp3

        if idx < 0:
            return None
        for item in livros_com_mp3():
            if item.book_id == book_id and idx in item.capitulos:
                p = item.pasta / f"cap{idx:04d}.mp3"
                if p.is_file():
                    return p
        # Sem copia no cache, sobra a que ele mandou guardar. Sem esta linha,
        # guardar um capitulo e depois estourar o teto tiraria a previa de um
        # arquivo que ele AINDA TEM no disco — o app perdendo o proprio arquivo.
        return export.caminho_guardado(book_id, idx)

    # -- espaco em disco ---------------------------------------------------- #
    def disco(self) -> dict:
        """Onde o programa escreve, quanto ocupa e o que da pra apagar.

        O medo dele, dito com essas palavras, era "o programa ficar grande
        demais em HD, ou sair espalhando arquivo pelo PC todo". As duas coisas
        ja eram falsas — `paths.py` concentra tudo numa pasta so e a poda
        por `limite_gb` existe desde o M5 — mas nao havia como ele **ver** isso,
        e promessa que so o codigo conhece nao tranquiliza ninguem.

        O somatorio e um `rglob` por pasta. E chamada de tela, sob demanda, com
        centenas de arquivos: alguns milissegundos. Nao entra no vigia.
        """
        limite = self.cfg.desempenho.cache.limite_gb
        pastas = []
        total = 0
        for d in paths.MAPA:
            caminho = d.caminho
            bytes_ = _tamanho_da_pasta(caminho)
            total += bytes_
            pastas.append(
                {
                    "chave": d.chave,
                    "titulo": d.titulo,
                    "explicacao": d.explicacao,
                    "descartavel": d.descartavel,
                    "caminho": str(caminho),
                    "bytes": bytes_,
                    "mb": round(bytes_ / 1024 / 1024, 1),
                }
            )
        cache = next((p for p in pastas if p["chave"] == "cache_audio"), None)
        raiz = paths.dados_usuario()
        junto_do_programa = raiz == paths.raiz_instalacao() / paths.PASTA_DADOS
        return {
            "raiz": str(raiz),
            # As duas metades da promessa "nao sai espalhando pelo PC": onde os
            # dados estao, e — quando nao deu pra ser junto do programa — que
            # foi o Windows que impediu, nao o programa que mudou de ideia.
            "junto_do_programa": junto_do_programa,
            "queria_junto": paths.modo_portatil(),
            "pastas": pastas,
            "total_mb": round(total / 1024 / 1024, 1),
            "limite_gb": limite,
            "limites_gb": list(LIMITES_GB),
            # Quanto do teto o audio ja ocupou. So o cache conta: o teto e dele.
            "usado_do_limite": (
                round(100 * cache["bytes"] / (limite * 1024**3), 1) if cache and limite > 0 else 0.0
            ),
        }

    def abrir_pasta(self, chave: str) -> dict:
        """Abre uma pasta NOSSA no Explorer. `chave`, nunca caminho.

        Ele quer achar o MP3 pra jogar no celular, e ditar um caminho de
        pasta de dados por telefone nao e um plano.
        """
        from aidiobook.ui.sistema import abrir_pasta

        caminho = paths.por_chave(chave)
        if caminho is None:
            return self._falhar(f"pasta desconhecida: {chave!r}")
        if not abrir_pasta(caminho):
            return self._falhar("nao consegui abrir a pasta neste sistema")
        return {"ok": True, "caminho": str(caminho)}

    def limpar(self, chave: str) -> dict:
        """Apaga o conteudo de uma pasta DESCARTAVEL. Devolve o que liberou.

        `descartavel` vem de `paths.MAPA` e nao de um argumento: `cache/parse`
        parece cache pelo nome e para livro OCRado e a unica copia do texto, e
        `export/` e justamente o que ele mandou guardar. Nenhum dos dois pode
        cair aqui por um `chave` errado vindo da rede.
        """
        d = next((x for x in paths.MAPA if x.chave == chave), None)
        if d is None:
            return self._falhar(f"pasta desconhecida: {chave!r}")
        if not d.descartavel:
            return self._falhar(f"{d.titulo} nao e apagavel — o conteudo nao volta")

        caminho = d.caminho
        antes = _tamanho_da_pasta(caminho)
        liberado = 0
        for filho in _filhos(caminho):
            try:
                if filho.is_dir():
                    shutil.rmtree(filho, ignore_errors=True)
                else:
                    filho.unlink()
            except OSError as exc:
                log.warning("nao consegui apagar %s: %s", filho, exc)
        liberado = antes - _tamanho_da_pasta(caminho)
        log.info("limpeza de %s: %.1f MB", chave, liberado / 1024 / 1024)
        self.bus.publicar("disco", **self.disco())
        return {"ok": True, "liberado_mb": round(liberado / 1024 / 1024, 1)}

    def podar_agora(self) -> dict:
        """Aplica o teto imediatamente. E o `podar()` do M5, a mando dele."""
        from aidiobook.player import audiocache

        limite = self.cfg.desempenho.cache.limite_gb
        if limite <= 0:
            return {"ok": True, "liberado_mb": 0.0}
        poda = audiocache.podar(limite)
        self.bus.publicar("disco", **self.disco())
        return {"ok": True, "liberado_mb": round(poda.liberado_bytes / 1024 / 1024, 1)}

    def _podar_se_precisar(self) -> None:
        """A poda rodando SOZINHA com o app aberto — o buraco que faltava.

        `podar(limite_gb)` existe desde o M5, mas o unico chamador era o fim do
        `render` da linha de comando. Pela janela — que e o unico jeito que ele
        vai usar — o cache crescia sem teto nenhum: cada capitulo ouvido
        somava ~45 MB de MP3 e uns 370 MB de PCM, pra sempre.

        Numa thread propria porque o `rglob` do somatorio toca disco e o vigia
        roda a cada 0,25 s alimentando o highlight da frase. E de dois em dois
        minutos porque o disco enche em horas, nao em segundos.
        """
        agora = time.monotonic()
        with self._lock:
            if self._podando or agora - self._podado_em < INTERVALO_PODA_S:
                return
            self._podado_em = agora
            self._podando = True
        threading.Thread(target=self._podar, name="poda", daemon=True).start()

    def _podar(self) -> None:
        try:
            from aidiobook.player import audiocache

            limite = self.cfg.desempenho.cache.limite_gb
            if limite <= 0:
                return
            poda = audiocache.podar(limite)
            if poda.liberado_bytes:
                self.bus.publicar("disco", **self.disco())
        except Exception:  # noqa: BLE001 - poda nunca derruba a leitura
            log.exception("poda automatica falhou")
        finally:
            with self._lock:
                self._podando = False

    # -- guardados para ouvir depois ---------------------------------------- #
    def guardados(self) -> dict:
        """Os MP3 que ele mandou guardar. Nao dependem de cache nem de acervo."""
        from aidiobook.player import export

        livros = []
        for lv in export.listar():
            capitulos = []
            for idx, nome in sorted(lv.capitulos.items()):
                # Sem `try` no `stat`: `export._ler_indice` so devolve capitulo
                # cujo arquivo EXISTE, entao um MP3 apagado por fora nao chega
                # aqui — ele desaparece um nivel abaixo, e o log de lá é quem
                # conta.
                p = lv.pasta / nome
                capitulos.append(
                    {
                        "idx": idx,
                        "humano": idx + 1,
                        "arquivo": nome,
                        "mb": round(p.stat().st_size / 1024 / 1024, 1),
                    }
                )
            livros.append(
                {
                    "book_id": lv.book_id,
                    "titulo": lv.titulo or f"Livro fora do catálogo ({lv.book_id[:8]})",
                    "pasta": str(lv.pasta),
                    "capitulos": capitulos,
                }
            )
        return {
            "livros": livros,
            "pasta": str(paths.dir_export()),
            "mb": round(export.bytes_em_disco() / 1024 / 1024, 1),
        }

    def guardar_capitulo(self, book_id: str, idx: int) -> dict:
        """Copia um capitulo do cache pra pasta que a poda nunca toca."""
        from aidiobook.player import export

        origem = self.mp3_do_capitulo(book_id, idx)
        if origem is None:
            return self._falhar("este capítulo ainda não tem MP3 pronto")

        do_catalogo = self._catalogo.por_id(book_id)
        titulo_livro = (do_catalogo.titulo if do_catalogo else "") or f"Livro {book_id[:8]}"

        # Titulo de capitulo so existe com o texto parseado, ou seja, com o
        # livro aberto. Sem ele o arquivo sai "04.mp3" em vez de
        # "04 - O Prologo.mp3" — feio, mas guardar tem que funcionar com o
        # acervo dele fora do ar, que e o dia em que isto mais importa.
        with self._lock:
            doc = self._doc
            aberto = self._book_id
        titulo_cap = ""
        if doc is not None and aberto == book_id:
            titulo_cap = next((c.title for c in doc.chapters if c.idx == idx), "")

        try:
            destino = export.guardar(
                origem,
                book_id=book_id,
                titulo_livro=titulo_livro,
                idx=idx,
                titulo_capitulo=titulo_cap,
            )
        except (OSError, ValueError) as exc:
            log.exception("nao consegui guardar o capitulo %d de %s", idx, book_id)
            return self._falhar(f"não consegui guardar: {exc}")

        self.bus.publicar("guardados", **self.guardados())
        return {"ok": True, "arquivo": destino.name, "pasta": str(destino.parent)}

    def apagar_guardado(self, book_id: str, idx: int) -> dict:
        from aidiobook.player import export

        liberado = export.apagar(book_id, idx)
        self.bus.publicar("guardados", **self.guardados())
        return {"ok": True, "liberado_mb": round(liberado / 1024 / 1024, 1)}

    # -- varredura ---------------------------------------------------------- #
    def varrer(self, *, incremental: bool = True) -> dict:
        """Dispara o scan numa thread e publica `biblioteca` enquanto anda.

        Numa thread porque o scan real dele levou **254 s** sobre a rede — uma
        requisicao HTTP que demora quatro minutos morre de timeout no navegador
        muito antes de terminar, e ele ficaria olhando pra uma tela parada sem
        saber se travou.

        Sem esta funcao a secao "Onde procurar livros" seria decorativa: ele
        adicionaria a pasta, salvaria, e nenhum livro apareceria ate alguem
        rodar `main.py scan` no terminal — o que ele nao vai fazer.
        """
        if not self.cfg.app.biblioteca.pastas:
            # Sem pasta nenhuma o scan "funciona": varre o conjunto vazio e
            # termina dizendo "0 livros analisados, 0 novos" — indistinguivel
            # de uma pasta que existe e esta vazia, e de um share fora do ar.
            # Ele tirou as pastas, mandou procurar, e a tela nao lhe disse nada.
            return {
                "ok": False,
                "erro": "Nenhuma pasta configurada. Adicione uma pasta e salve antes de procurar.",
            }

        with self._lock:
            if self._varredura is not None and self._varredura.is_alive():
                return {"ok": False, "erro": "a varredura ja esta rodando"}
            t = threading.Thread(
                target=self._varrer, kwargs={"incremental": incremental},
                name="varredura", daemon=True,
            )
            self._varredura = t
        t.start()
        return {"ok": True}

    def _varrer(self, *, incremental: bool) -> None:
        from aidiobook.library.scanner import escanear, explicar_pasta_ruim

        bib = self.cfg.app.biblioteca
        self.bus.publicar("biblioteca", fase="comecou", feitos=0, total=0)

        ultimo = [0.0]

        def progresso(feitos: int, total: int, _arq: Path) -> None:
            # No maximo 4 eventos por segundo: sao 352 livros e cada evento
            # atravessa o WebSocket. O gargalo aqui e a rede do share, nao a UI.
            agora = time.monotonic()
            if agora - ultimo[0] < 0.25 and feitos != total:
                return
            ultimo[0] = agora
            self.bus.publicar("biblioteca", fase="analisando", feitos=feitos, total=total)

        try:
            res = escanear(
                self._catalogo,
                list(bib.pastas),
                extensoes=list(bib.extensoes),
                ignorar=list(bib.ignorar),
                incremental=incremental,
                progresso=progresso,
            )
        except Exception as exc:  # noqa: BLE001 - pasta de rede fora do ar, etc.
            log.exception("varredura falhou")
            self.bus.publicar("biblioteca", fase="erro", msg=str(exc))
            self.bus.publicar("erro", msg=f"a varredura falhou: {exc}")
            return

        self.bus.publicar(
            "biblioteca",
            fase="terminou",
            feitos=getattr(res, "analisados", 0),
            total=getattr(res, "encontrados", 0),
            novos=getattr(res, "novos", 0),
            # A pasta que nao abriu vai junto do "pronto". Ela nao e erro (as
            # outras raizes foram varridas normalmente), mas calar sobre ela
            # faz "0 livros" parecer resposta quando e sintoma.
            inacessiveis=list(getattr(res, "inacessiveis", ())),
            # E, quando da pra saber POR QUE, a explicacao vai junto: a
            # mensagem generica ("o computador esta ligado?") manda ele
            # procurar o problema na maquina errada quando o caminho e que
            # esta incompleto.
            dicas=[d for p in getattr(res, "inacessiveis", ()) if (d := explicar_pasta_ruim(p))],
        )

    def salvar_pronuncias(self, itens: list[dict]) -> dict:
        """Reescreve o dicionario de pronuncia inteiro na camada de usuario.

        Inteiro e nao incremental porque a tela mostra a lista toda: gravar so o
        que mudou exigiria saber o que foi apagado, e apagar e metade do uso
        (ele erra a grafia, ouve, e tira).
        """
        import yaml

        from aidiobook.paths import dir_config_usuario

        palavras = {
            str(i.get("palavra", "")).strip(): str(i.get("fala", "")).strip()
            for i in itens
            if str(i.get("palavra", "")).strip()
        }
        destino = dir_config_usuario() / "pronuncias.yaml"
        try:
            destino.parent.mkdir(parents=True, exist_ok=True)
            tmp = destino.with_suffix(".yaml.tmp")
            with tmp.open("w", encoding="utf-8") as fh:
                fh.write("# Escrito pela tela de Ajustes do A.Idio Book.\n")
                yaml.safe_dump({"palavras": palavras}, fh, allow_unicode=True, sort_keys=True)
            tmp.replace(destino)
        except OSError as exc:
            return self._falhar(f"nao consegui salvar as pronuncias: {exc}")
        return {"ok": True, "total": len(palavras)}

    # -- comandos ----------------------------------------------------------- #
    def comando(self, msg: dict, *, origem: str | None = None) -> dict:
        """Um dict do WebSocket -> uma acao. Verbo desconhecido nao derruba nada.

        `origem` e o id do celular que mandou (None = este PC).
        """
        verbo = str(msg.get("verbo", ""))
        with self._lock:
            player = self._player
            saida = self._saida
        if player is None:
            return {"ok": False, "erro": "nenhum livro aberto"}

        try:
            if saida is not None:
                if (
                    verbo in self._VERBOS_DE_COMECAR
                    and origem != saida.id
                    and not self.celular_conectado(saida.id)
                ):
                    return self._tocar_aqui_sem_o_celular(saida)
                return self._despachar_remoto(player, verbo, msg)
            return self._despachar(player, verbo, msg)
        except Exception as exc:  # noqa: BLE001 - comando de UI nunca derruba o app
            log.exception("comando %r falhou", verbo)
            return self._falhar(f"{verbo} falhou: {exc}")

    def _despachar(self, player: Any, verbo: str, msg: dict) -> dict:
        if verbo == "tocar":
            de_ord = msg.get("ord")
            player.tocar(de_ord=int(de_ord) if de_ord is not None else None)
        elif verbo == "pausar":
            player.pausar()
            self._salvar_progresso(player, forcar=True)
        elif verbo == "retomar":
            player.retomar()
        elif verbo == "alternar":
            player.alternar_pausa()
        elif verbo == "parar":
            player.parar()
            self._salvar_progresso(player, forcar=True)
        elif verbo == "proxima_frase":
            player.proxima_frase()
        elif verbo == "frase_anterior":
            player.frase_anterior()
        elif verbo == "proximo_capitulo":
            player.proximo_capitulo()
        elif verbo == "capitulo_anterior":
            player.capitulo_anterior()
        elif verbo == "ir_para":
            player.ir_para_ord(int(msg.get("ord", 0)))
        elif verbo == "pular":
            player.pular(int(msg.get("n", 0)))
        elif verbo == "velocidade":
            player.mudar_velocidade(float(msg.get("valor", 1.0)))
        elif verbo == "acelerar":
            player.acelerar(int(msg.get("passos", 1)))
        elif verbo == "marcar":
            # Inativo: nenhuma tela manda mais este verbo (ver `Catalogo`, secao
            # marcadores). Fica por ora, pra nao jogar fora um recurso testado.
            a = player.agora()
            id_ = self._catalogo.adicionar_marcador(
                self._book_id, a.pos.sentence_ord, str(msg.get("nota", ""))
            )
            return {"ok": True, "id": id_}
        else:
            return {"ok": False, "erro": f"comando desconhecido: {verbo!r}"}
        self._publicar_agora(forcar=True)
        return {"ok": True}

    # Verbos que so mudam o que o alto-falante faz: com o audio no celular, vao
    # pra ele como estao.
    _VERBOS_DE_TOQUE = frozenset({"tocar", "pausar", "retomar", "alternar", "parar"})
    _VERBOS_DE_COMECAR = frozenset({"tocar", "retomar", "alternar"})

    def _tocar_aqui_sem_o_celular(self, disp: Any) -> dict:
        """Play com o audio num celular que nao esta conectado (app fechado,
        fora do Wi-Fi). O `controle` nao teria pra onde ir e nada tocaria: o
        audio volta pra este PC, de onde o celular parou, e toca aqui."""
        with self._lock:
            self._remoto_estado = "tocando"  # o `ouvir_aqui` toca de onde estava
        log.info("play com o audio no celular %s desconectado: volta pro PC", disp.nome)
        self.ouvir_aqui()
        self.bus.publicar(
            "aviso", msg=f"{disp.nome} não está conectado. O áudio voltou para este PC."
        )
        return {"ok": True, "voltou_pro_pc": True}

    def _despachar_remoto(self, player: Any, verbo: str, msg: dict) -> dict:
        """Um comando (do PC ou do proprio celular) com o audio no celular.

        Quem toca e o celular, entao o comando vira um evento `controle` pra
        ele. Os saltos sao resolvidos AQUI, contra a trilha, e chegam la como
        `ir_para` com o `ord` pronto: e a mesma regra de "frase anterior" e
        "capitulo anterior" do player do PC, sem uma segunda copia no celular.

        Velocidade e diferente: quem narra e o PC, entao ela muda o player
        daqui (o cache e chaveado por ela) e o celular so joga fora o que ja
        tinha guardado na velocidade velha.
        """
        with self._lock:
            disp = self._saida
            atual = self._remoto_ord
        trilha = player.trilha
        i = trilha.indice_mais_proximo(atual) if atual is not None else 0
        alvo: int | None = None
        if verbo in self._VERBOS_DE_TOQUE:
            self.bus.publicar("controle", para=disp.id, verbo=verbo)
            return {"ok": True, "no_celular": True}
        if verbo == "proxima_frase":
            alvo = i + 1
        elif verbo == "frase_anterior":
            alvo = i - 1
        elif verbo == "proximo_capitulo":
            alvo = trilha.capitulo_seguinte(i)
        elif verbo == "capitulo_anterior":
            alvo = trilha.capitulo_anterior(i)
        elif verbo == "pular":
            alvo = i + int(msg.get("n", 0))
        elif verbo == "ir_para":
            alvo = trilha.indice_mais_proximo(int(msg.get("ord", 0)))
        elif verbo in ("velocidade", "acelerar"):
            if verbo == "velocidade":
                valor = player.mudar_velocidade(float(msg.get("valor", 1.0)))
            else:
                valor = player.acelerar(int(msg.get("passos", 1)))
            self.bus.publicar("controle", para=disp.id, verbo="velocidade", valor=valor)
            self._publicar_agora(forcar=True)
            return {"ok": True, "velocidade": valor}
        else:
            return {"ok": False, "erro": f"comando desconhecido: {verbo!r}"}
        if alvo is None:
            return {"ok": True}
        ord_ = trilha[max(0, min(alvo, len(trilha) - 1))].ord
        with self._lock:
            self._remoto_ord = ord_
            self._visto = None  # salto nao e leitura
        player.ir_para_ord(ord_)
        self.bus.publicar("controle", para=disp.id, verbo="ir_para", ord=ord_)
        self._publicar_agora(forcar=True)
        return {"ok": True, "ord": ord_}

    # -- retrato ------------------------------------------------------------ #
    def status(self) -> dict:
        """O que uma conexao nova recebe antes do primeiro evento."""
        with self._lock:
            player, doc = self._player, self._doc
        base: dict[str, Any] = {
            "livro_aberto": player is not None,
            "book_id": self._book_id,
            "titulo": getattr(doc, "title", ""),
            "velocidades": list(VELOCIDADES),
            "acessibilidade": self.cfg.app.acessibilidade.model_dump(),
        }
        if player is not None:
            base["agora"] = self._agora(player)
            base.update(self.capitulos())
        base["saida"] = self.saida()
        return base

    def _agora(self, player: Any) -> dict:
        """O `agora` do player, com o estado do CELULAR quando o audio esta la.

        Com a saida no celular o player daqui esta parado de proposito, e
        mostrar "fim" na barra do PC seria mentir sobre o que ele esta ouvindo.
        """
        d = _agora_dict(player.agora())
        with self._lock:
            disp, estado = self._saida, self._remoto_estado
        if disp is not None:
            d["estado"] = estado
        d["saida"] = self.saida()
        return d

    def medidor(self) -> dict:
        """CPU/RAM **do proprio processo** — a restricao no. 2 virando numero.

        Do processo e nao do sistema de proposito: o que ele quer saber e "o
        audiobook esta atrapalhando o Blender?", e o total da maquina responde
        outra pergunta. O `%` do sistema aparece junto so porque e ele que
        decide se o pre-render pausa.
        """
        import psutil

        with self._lock:
            player = self._player
        render = getattr(player, "prerender", None) if player else None
        try:
            ram_mb = self._proc.memory_info().rss / 1024 / 1024
            cpu_proc = self._cpu_do_processo()
        except psutil.Error:
            ram_mb = cpu_proc = 0.0
        return {
            # Dividido pelos nucleos: o psutil devolve ate 100% POR NUCLEO (1200%
            # nesta maquina de 12), e "o app esta em 380%" nao responde a
            # pergunta dele, que e quanto da maquina sobrou pro Blender.
            "cpu_processo": round(cpu_proc / max(1, psutil.cpu_count(logical=True) or 1), 1),
            "cpu_processo_nucleos": round(cpu_proc / 100.0, 2),
            "cpu_sistema": round(self._cpu.ler(), 1),
            "ram_mb": round(ram_mb, 1),
            "nucleos": psutil.cpu_count(logical=True) or 0,
            "teto_nucleos": self.cfg.desempenho.inferencia.threads,
            # `Renderizador.estado` ja e a frase que a tela mostra — "pausado
            # (CPU 87%)", "cap. 4, frase 1840", "em dia". Nao reescrever aqui:
            # e o mesmo texto que o painel do `play` mostra, e ver o mesmo
            # estado nos dois lugares e o que torna o criterio do M6 conferivel.
            "prerender": getattr(render, "estado", "sem livro"),
            "sintetizadas": getattr(render, "sintetizadas", 0),
            "do_cache": getattr(render, "do_cache", 0),
        }

    def _cpu_do_processo(self) -> float:
        """`cpu_percent` do processo com janela propria — nao 0,0 pro segundo.

        `Process.cpu_percent(interval=None)` mede "desde a chamada anterior
        NESTA instancia" e **zera a janela ao ler**. Aqui ha dois leitores: a
        thread do vigia, que publica o evento `medidor` a cada segundo, e o
        `GET /api/medidor` da tela Desempenho. Quem chegar em segundo lugar le
        uma janela de milissegundos e recebe 0,0 — e o processo pode estar em
        100%. Medido:

            leitor A (1 s de janela): 100.0
            leitor B logo depois    :   0.0

        Entao a leitura crua acontece no maximo uma vez por
        `INTERVALO_MEDIDOR_S` e os dois leitores compartilham o resultado. E o
        mesmo remedio que `MedidorDeCPU` aplica ao `%` do sistema, pelo mesmo
        motivo (ver `tts/resources.py`); o alvo aqui e outro estado global do
        psutil, o da instancia de `Process`.
        """
        with self._lock:
            agora = time.monotonic()
            if agora - self._cpu_proc_em >= INTERVALO_MEDIDOR_S:
                self._cpu_proc_em = agora
                self._cpu_proc = self._proc.cpu_percent(interval=None)
            return self._cpu_proc

    # -- a thread que consulta ---------------------------------------------- #
    def _iniciar_vigia(self) -> None:
        if self._vigia and self._vigia.is_alive():
            return
        self._parar.clear()
        self._vigia = threading.Thread(target=self._vigiar, name="ui-vigia", daemon=True)
        self._vigia.start()

    def _vigiar(self) -> None:
        while not self._parar.wait(INTERVALO_AGORA_S):
            # Antes do `player is None`: fechar o livro e exatamente o momento
            # em que sobra cache e o processo esta ocioso pra podar.
            self._podar_se_precisar()
            with self._lock:
                player = self._player
            if player is None:
                continue
            try:
                self._publicar_agora()
                # Com o audio no celular o player daqui esta parado; quem conta
                # a leitura e o `posicao_remota`, com o que o celular tocou.
                if self._saida is None:
                    self._acompanhar_leitura(player)
                self._salvar_progresso(player)
                self._publicar_medidor()
            except Exception:  # noqa: BLE001 - o vigia nunca morre calado
                log.exception("vigia da UI falhou numa volta")

    def _publicar_agora(self, *, forcar: bool = False) -> None:
        with self._lock:
            player = self._player
        if player is None:
            return
        d = self._agora(player)
        # So o que muda vira evento. Sem isto seriam 4 mensagens por segundo por
        # conexao durante 10 h de livro, quase todas identicas.
        interessa = (d["ord"], d["estado"], d["velocidade"], d["saida"]["id"])
        anterior = self._ultimo_agora.get("_chave")
        if not forcar and anterior == interessa:
            return
        self._ultimo_agora = {**d, "_chave": interessa}
        self.bus.publicar("agora", **d)

    def _publicar_medidor(self) -> None:
        agora = time.monotonic()
        if agora - self._medido_em < INTERVALO_MEDIDOR_S:
            return
        self._medido_em = agora
        m = self.medidor()
        if m["prerender"] != self._ultimo_prerender:
            self._ultimo_prerender = m["prerender"]
            self.bus.publicar("prerender", estado=m["prerender"])
        self.bus.publicar("medidor", **m)

    # -- progresso ---------------------------------------------------------- #
    def _salvar_progresso(self, player: Any, *, forcar: bool = False) -> None:
        agora = time.monotonic()
        if not forcar and agora - self._salvo_em < INTERVALO_PROGRESSO_S:
            return
        self._salvo_em = agora
        if not self._book_id:
            return
        a = player.agora()
        ouvido = max(0.0, a.segundos_ouvidos - self._ouvido_inicial) + self._ouvidos_remotos
        # So grava quem ouviu ou mudou de lugar — ver "Abrir RETOMA" no topo.
        # Sem isto, abrir um livro so pra olhar regravava a posicao, e abrir um
        # livro nunca lido o punha no "Continuar" da Biblioteca.
        if ouvido < OUVIU_S and a.pos.sentence_ord == self._ord_carregado:
            return
        self._catalogo.salvar_progresso(
            Progresso(
                book_id=self._book_id,
                capitulo_idx=a.pos.chapter_idx,
                bloco_idx=a.pos.block_idx,
                frase_idx=a.pos.sentence_idx,
                frase_ord=a.pos.sentence_ord,
                frase_texto=a.texto,
                # Acumulado: o contador do player e DESTA sessao, e gravar so ele
                # zerava o "X min ouvidos" do cartao a cada vez que o livro abria.
                ouvidos_s=self._ouvidos_base + ouvido,
                atualizado_em=time.time(),
            )
        )

    def retomar_de_onde_parou(self) -> int | None:
        """O `ord` salvo do livro aberto, ou `None` se e a primeira vez.

        Devolve o `ord` e nao um indice porque o `ord` e o endereco que
        sobrevive: indice depende da trilha montada agora, e a trilha muda se
        `pular_legendas` mudar.
        """
        if not self._book_id:
            return None
        p = self._catalogo.progresso(self._book_id)
        return p.frase_ord if p else None

    # -- erro --------------------------------------------------------------- #
    def _falhar(self, msg: str) -> dict:
        """Erro que o usuario VE. Ate o M5 uma falha graciosa so ia pro log."""
        log.warning("%s", msg)
        self.bus.publicar("erro", msg=msg)
        return {"ok": False, "erro": msg}


def _rotulo_da_raiz(raiz: Path, i: int) -> str:
    """Nome curto da raiz, nunca o caminho: esta lista vai pro celular.

    Raiz que e um compartilhamento de rede inteiro tem `.name` vazio, e
    `str(raiz)` levaria o nome do servidor pela rede (auditoria de
    2026-12-05). Fica o nome do compartilhamento (`Livros`) ou a letra (`D:`).
    """
    if raiz.name:
        return raiz.name
    ultimo = raiz.drive.replace("/", "\\").rstrip("\\").rsplit("\\", 1)[-1]
    return ultimo or f"Pasta {i + 1}"


def pasta_na_biblioteca(caminho: Path, raizes: list[Path]) -> list[str]:
    """As pastas do livro a partir da raiz da biblioteca: `["Classicos"]`.

    E o que a Biblioteca usa pra navegar por pasta (ele separa os livros por
    genero em pastas). Lista de nomes e nao um caminho com barra: a tela so
    precisa dos nomes, e assim nao ha separador de sistema pra interpretar.

    Com mais de uma raiz, o nome da raiz entra na frente — senao duas pastas
    "Ficcao" de raizes diferentes virariam a mesma. Livro fora de qualquer raiz
    (o ultimo caminho de um ausente, ou um `play` avulso) cai na pasta do
    proprio arquivo.
    """
    pai = caminho.parent
    for i, raiz in enumerate(raizes):
        try:
            partes = list(pai.relative_to(raiz).parts)
        except ValueError:
            continue
        if len(raizes) > 1:
            partes.insert(0, _rotulo_da_raiz(raiz, i))
        return partes
    return [pai.name] if pai.name else []


def _tamanho_da_pasta(caminho: Path) -> int:
    """Bytes de uma arvore. Arquivo que sumiu no meio da varredura vale zero.

    Um `sum(...)` direto quebra com `FileNotFoundError` quando o pre-render
    fecha um `.tmp` entre o `rglob` e o `stat` — e a tela de espaco em disco
    derrubar a leitura por causa disso seria absurdo.
    """
    total = 0
    try:
        for p in caminho.rglob("*"):
            try:
                if p.is_file():
                    total += p.stat().st_size
            except OSError:
                continue
    except OSError as exc:
        log.warning("nao consegui medir %s: %s", caminho, exc)
    return total


def _filhos(caminho: Path) -> list[Path]:
    """Conteudo direto de uma pasta, ou lista vazia. Nunca levanta."""
    try:
        return list(caminho.iterdir())
    except OSError as exc:
        log.warning("nao consegui listar %s: %s", caminho, exc)
        return []


def _e_arquivo(caminho: Path) -> bool:
    """`Path.is_file()` que nao levanta quando a pasta de rede sumiu.

    `is_file()` **parece** devolver `False` pra qualquer coisa inacessivel, mas
    so engole um conjunto pequeno de erros (arquivo/pasta inexistente, laco de
    link). Com o share dele fora do ar o Windows devolve `WinError 1272`
    ("politicas de seguranca bloqueiam o acesso de convidado"), que nao esta
    nesse conjunto: a excecao sobe e o clique num livro vira **500** em vez de
    um aviso legivel.

    Isso nao e caso raro aqui — o acervo mora num HD externo/pasta de rede que
    vive desconectado (o mesmo motivo pelo qual `continuar()` nao filtra
    `ausente`). Toda checagem de caminho do acervo tem que passar por aqui.
    """
    try:
        return caminho.is_file()
    except OSError as exc:
        log.warning("nao consegui checar %s: %s", caminho, exc)
        return False


def _wav(audio: Any, sample_rate: int) -> bytes:
    """float32 mono -> WAV PCM 16 bits, em memoria. Formato que todo player toca.

    16 bits e nao float: metade do tamanho na rede, e o ouvido nao distingue
    — o cache em disco ja guarda int16 pelo mesmo motivo.
    """
    import io
    import wave

    from aidiobook.tts.base import para_int16

    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(sample_rate))
        w.writeframes(para_int16(audio).tobytes())
    return buf.getvalue()


def _agora_dict(a: Any) -> dict:
    return {
        "estado": a.estado.value,
        "indice": a.indice,
        "ord": a.pos.sentence_ord,
        "capitulo": a.capitulo,
        "capitulo_humano": a.capitulo_humano,
        "titulo_capitulo": a.titulo_capitulo,
        "texto": a.texto,
        "idioma": a.idioma,
        "percentual": round(a.percentual, 5),
        "percentual_capitulo": round(a.percentual_capitulo, 4),
        "segundos_ouvidos": round(a.segundos_ouvidos, 1),
        "ring_segundos": round(a.ring_segundos, 1),
        "underruns": a.underruns,
        "velocidade": a.velocidade,
    }
