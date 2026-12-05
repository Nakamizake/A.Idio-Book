"""Quem transforma frase em audio — e o worker que corre na frente.

O modulo tem **um** objeto publico, `Renderizador`, e ele e o unico ponto do app
que sintetiza. Nao e organizacao: e o que faz a restricao no. 2 continuar
valendo com duas threads querendo audio ao mesmo tempo.

## Por que a sintese e serializada

`performance.yaml > inferencia.threads: 4` e um teto **por sessao ONNX**. Duas
inferencias simultaneas nao usam 4 nucleos, usam 8 — e ai o app toma metade da
maquina justamente quando ele esta renderizando alguma coisa no Blender. O lock
de sintese existe por isso, e nao por medo de thread-safety do onnxruntime (o
`InferenceSession.run` e thread-safe).

O custo e conhecido e esta medido: o feeder pode esperar **uma** frase em voo do
pre-render, ~0,3 s de relogio pra uma frase de 1 s (RTF 0,29 medido no M4).
Contra um ring de 30 s, e ruido. Ainda assim o worker cede a vez pelo
`_urgente` — ele **nao comeca** uma frase nova enquanto o feeder espera.

## Por que o pre-render tambem e o unico escritor do cache

`EscritaDeCapitulo` faz append num `.pcm` com um `.idx.jsonl` ao lado, e o
indice manda no PCM (ver `audiocache`). Dois appenders no mesmo arquivo
embaralhariam os dois. Como todo audio nasce aqui, ha um escritor so por
construcao, sem precisar de um lock de arquivo espalhado pelo app.

## O throttle e o que o M5 tem que provar

`pausar_se_cpu_acima_de: 80` e a linha que faz o app sair da frente dele
sozinho. Repare que quem pausa e **so o worker**: o feeder continua, porque o
streaming e o que ele esta ouvindo agora. Sob carga total o streaming sozinho
roda a RTF 0,574 (M4) — sobra 1,74x, entao pausar o pre-render nao engasga a
leitura.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import TYPE_CHECKING

from aidiobook.tts.base import TTSIndisponivel, aparar_silencio
from aidiobook.tts.resources import MedidorDeCPU

if TYPE_CHECKING:  # pragma: no cover - so anotacao
    from collections.abc import Callable

    import numpy as np

    from aidiobook.player.audiocache import CacheDeAudio, EscritaDeCapitulo, Passo
    from aidiobook.player.position import Etapa, Trilha
    from aidiobook.settings import Prerender
    from aidiobook.tts.registry import Sintetizador

    # Devolve um `CacheDeAudio` JA preparado para o perfil corrente. E funcao e
    # nao objeto pronto porque ela precisa rodar depois da troca de velocidade,
    # com o lock na mao (ver `mudar_velocidade`).
    FabricaDeCache = Callable[[], CacheDeAudio]

log = logging.getLogger(__name__)

# Quanto o worker dorme quando NAO ha o que fazer (em dia, pausado por CPU, ou
# desligado). Curto o bastante pra retomar logo depois que ele fecha o Blender.
ESPERA_OCIOSA_S = 1.0

# Quanto ele dorme entre duas frases quando esta trabalhando. Nao e zero de
# proposito: da a vez pro feeder e pro callback antes de reentrar no ONNX.
ESPERA_ATIVA_S = 0.02

# Teto de arquivos de capitulo abertos ao mesmo tempo. 4 = o capitulo do feeder
# + `capitulos_a_frente` com folga.
MAX_CAPITULOS_ABERTOS = 4

# De quanto em quanto tempo olhar se algum capitulo ja fechou e merece MP3.
# Precisa ser um relogio e nao "quando nao houver mais nada a sintetizar":
# numa primeira leitura de um livro de 10 h o worker NUNCA fica em dia, e o
# capitulo 1 ficaria sem camada B ate o livro acabar. Medido num teste de
# ponta a ponta: com a consolidacao so no ocioso, zero MP3 sairam.
INTERVALO_CONSOLIDA_S = 5.0

# Se outra thread ja esta sintetizando a frase que eu quero, espero por ela.
# Generoso: uma frase longa numa maquina ocupada passa de 3 s.
ESPERA_EM_VOO_S = 30.0


class Renderizador:
    """Frase -> audio, via cache quando da, sintetizando quando nao da.

    Dono do `Sintetizador` e do `CacheDeAudio`; fecha os dois no `fechar()`.
    Trocar de voz ou de velocidade **nao** se faz aqui: o cache e chaveado por
    perfil, entao o certo e fechar este e construir outro (e o que o player
    faz).
    """

    def __init__(
        self,
        sint: Sintetizador,
        cache: CacheDeAudio,
        trilha: Trilha,
        cfg: Prerender,
        *,
        livro_inteiro: bool = False,
    ) -> None:
        self._sint = sint
        self._cache = cache
        self._trilha = trilha
        self._cfg = cfg
        # "Preparar o livro" (M7): a janela vira o livro todo e o worker ignora
        # `ativo`/`capitulos_a_frente`, que existem pra limitar o que o app faz
        # POR CONTA PROPRIA. Aqui ele pediu, com nome e botao. O que NAO muda e
        # o throttle de CPU: continua valendo a restricao no. 2, e e o que
        # permite deixar preparando e ir usar a maquina.
        self._livro_inteiro = livro_inteiro

        self._lock_sintese = threading.Lock()
        self._lock_arquivo = threading.RLock()
        self._escritas: dict[int, EscritaDeCapitulo] = {}
        self._em_voo: dict[tuple[int, int], threading.Event] = {}
        # Frases que ja falharam. Sem isto, uma frase que o engine sempre recusa
        # faria o worker tentar de novo pra sempre e o capitulo nunca fechar.
        self._falhadas: set[tuple[int, int]] = set()

        self._urgente = threading.Event()
        self._parar = threading.Event()
        # Ligado quando nao ha mais nada pendente NA JANELA. Quem prepara o
        # livro (M7) espera nisto em vez de ficar varrendo a trilha de fora: a
        # varredura ja acontece aqui dentro uma vez por volta, e refaze-la de
        # outra thread abriria os arquivos de indice de todos os capitulos a
        # cada olhada — I/O de sobra pra atrapalhar o que se quer medir.
        self.em_dia = threading.Event()
        self._worker: threading.Thread | None = None
        self._cursor = 0
        self._medidor = MedidorDeCPU()
        self._proxima_consolidacao = 0.0

        # Diagnostico — o painel do `play` mostra isto, e e como se confere
        # com os olhos que o pre-render se auto-pausou.
        self.estado = "desligado"
        self.cpu = 0.0
        self.sintetizadas = 0
        self.do_cache = 0
        self.mp3_escritos = 0

    # -- leitura do cache --------------------------------------------------- #
    def _escrita(self, capitulo: int) -> EscritaDeCapitulo:
        """Handle de escrita de um capitulo, aberto sob demanda.

        Abrir ja trunca o `.pcm` ate a ultima frase indexada (ver `audiocache`),
        entao a primeira coisa que acontece com um capitulo interrompido e ele
        virar consistente.
        """
        with self._lock_arquivo:
            escrita = self._escritas.pop(capitulo, None)
            if escrita is None:
                if len(self._escritas) >= MAX_CAPITULOS_ABERTOS:
                    # `dict` mantem ordem de insercao e o `pop`/reinsercao
                    # abaixo faz dela ordem de USO: o primeiro item e o
                    # capitulo ha mais tempo sem tocar.
                    velho = next(iter(self._escritas))
                    self._escritas.pop(velho).fechar()
                escrita = self._cache.abrir_capitulo(capitulo).abrir()
            self._escritas[capitulo] = escrita
            return escrita

    def em_cache(self, etapa: Etapa) -> bool:
        with self._lock_arquivo:
            return self._escrita(etapa.capitulo).ja_tem(etapa.ord)

    def _do_cache(self, capitulo: int, ord_: int) -> np.ndarray | None:
        with self._lock_arquivo:
            escrita = self._escrita(capitulo)
            if not escrita.ja_tem(ord_):
                return None
            return self._cache.ler(capitulo, ord_, indice=escrita.indice)

    # -- a operacao central ------------------------------------------------- #
    def obter(self, etapa: Etapa, *, urgente: bool = False) -> np.ndarray | None:
        """O audio de uma frase, pronto pro ring. `None` = nao deu.

        `urgente=True` e o feeder falando: o worker para de pegar frase nova
        enquanto isto durar. `None` nao interrompe a leitura — o player pula a
        frase e segue, porque perder uma frase e ruim e perder o livro e pior.
        """
        chave = (etapa.capitulo, etapa.ord)
        # Duas voltas: a segunda existe pro caso de eu ter esperado outra thread
        # e o resultado dela ter ido pra um cache que nao e mais o meu (troca de
        # velocidade no meio). Ai eu mesmo sintetizo, em vez de devolver `None`
        # e o player pular uma frase por causa de uma corrida.
        for _volta in range(2):
            audio = self._do_cache(*chave)
            if audio is not None:
                self.do_cache += 1
                return audio
            if chave in self._falhadas:
                return None

            # Alguem ja esta fazendo esta frase? Espero em vez de sintetizar de
            # novo — o caso real e o feeder alcancando o worker na mesma frase.
            with self._lock_arquivo:
                em_curso = self._em_voo.get(chave)
                meu = em_curso is None
                if em_curso is None:
                    em_curso = self._em_voo[chave] = threading.Event()

            if not meu:
                em_curso.wait(ESPERA_EM_VOO_S)
                continue

            try:
                return self._sintetizar(etapa, urgente=urgente)
            finally:
                with self._lock_arquivo:
                    self._em_voo.pop(chave, None)
                em_curso.set()
        return None

    def _sintetizar(self, etapa: Etapa, *, urgente: bool) -> np.ndarray | None:
        chave = (etapa.capitulo, etapa.ord)
        if urgente:
            self._urgente.set()
        try:
            with self._lock_sintese:
                fala = self._sint.falar(etapa.frase.speech, idioma=etapa.frase.lang)
        except TTSIndisponivel:
            # Modelo faltando nao e "pula a frase", e "o app nao consegue
            # falar". Sobe pra quem chamou decidir (a CLI mostra e sai).
            raise
        except Exception:  # noqa: BLE001 - uma frase ruim nao mata o livro
            log.exception("falha ao sintetizar a frase %d", etapa.ord)
            self._falhadas.add(chave)
            return None
        finally:
            if urgente:
                self._urgente.clear()

        audio = aparar_silencio(fala.audio)
        with self._lock_arquivo:
            escrita = self._escrita(etapa.capitulo)
            if not escrita.ja_tem(etapa.ord):
                escrita.gravar(etapa.ord, audio)
        self.sintetizadas += 1
        return audio

    # -- troca de velocidade ------------------------------------------------ #
    def mudar_velocidade(self, velocidade: float, fabrica_cache: FabricaDeCache) -> None:
        """Muda a velocidade e troca o cache de audio junto — atomicamente.

        Os dois andam juntos porque o cache e chaveado por velocidade (§5 do
        PLANO): audio a 1,0x e audio a 1,5x sao arquivos diferentes, e reusar um
        pelo outro faria o livro mudar de ritmo no meio do capitulo.

        Tudo sob `_lock_sintese` porque o momento perigoso e a frase em voo: sem
        o lock, ela sairia na velocidade nova e seria gravada no cache velho.
        A `fabrica` roda aqui dentro justamente para ler o perfil ja atualizado.
        """
        with self._lock_sintese, self._lock_arquivo:
            for escrita in self._escritas.values():
                escrita.fechar()
            self._escritas.clear()
            self._falhadas.clear()
            self._sint.velocidade = velocidade
            self._cache = fabrica_cache()

    @property
    def cache(self) -> CacheDeAudio:
        return self._cache

    # -- o worker ----------------------------------------------------------- #
    def acompanhar(self, indice: int) -> None:
        """Onde o feeder esta. O worker so trabalha DEPOIS deste ponto."""
        self._cursor = max(0, indice)

    @property
    def ligado(self) -> bool:
        """`capitulos_a_frente: 0` e "so streaming", nao "zero de folga".

        Sem o worker, o feeder ainda sintetiza sob demanda e ainda grava no
        cache — o que muda e que nada corre na frente. E o modo mais leve
        possivel sem perder a segunda escuta de graca.
        """
        return self._livro_inteiro or (self._cfg.ativo and self._cfg.capitulos_a_frente > 0)

    @property
    def falhas(self) -> int:
        """Frases que o engine recusou e que o worker nao tenta mais.

        Entra na conta de progresso de quem prepara o livro: sem isso, um livro
        com uma frase impossivel ficaria em "998 de 999" pra sempre, e o worker
        ja teria desistido dela ha muito tempo.

        Sem lock de proposito: `len` de um `set` e atomico sob a GIL, e pegar o
        `_lock_arquivo` aqui faria a tela esperar o worker terminar um `write`
        de PCM so pra contar um numero.
        """
        return len(self._falhadas)

    def iniciar(self, indice: int = 0) -> None:
        self.acompanhar(indice)
        if not self.ligado:
            self.estado = "so streaming" if self._cfg.ativo else "desligado"
            return
        if self._worker is not None:
            return
        self._worker = threading.Thread(target=self._trabalhar, name="prerender", daemon=True)
        self._worker.start()

    def _janela(self) -> int:
        """Ultimo indice da trilha que o worker pode tocar.

        `capitulos_a_frente: 0` significa "so streaming": o worker nao existe
        pra frente nenhuma, so termina o capitulo em que ele esta. Sem esse
        limite o app renderizaria o livro de 10 h inteiro na primeira sessao —
        1,7 GB e horas de CPU que ninguem pediu.
        """
        caps = self._trilha.capitulos
        if self._livro_inteiro or not caps or self._cursor >= len(self._trilha):
            return len(self._trilha) - 1
        atual = self._trilha[min(self._cursor, len(self._trilha) - 1)].capitulo
        try:
            i = caps.index(atual)
        except ValueError:  # pragma: no cover - capitulo sem etapa
            return len(self._trilha) - 1
        alvo = i + max(0, self._cfg.capitulos_a_frente)
        if alvo >= len(caps) - 1:
            return len(self._trilha) - 1
        # Ultimo indice do capitulo `alvo` = o anterior ao inicio do seguinte.
        seguinte = self._trilha.inicio_do_capitulo(caps[alvo + 1])
        return (seguinte - 1) if seguinte is not None else len(self._trilha) - 1

    def _proxima_pendente(self) -> Etapa | None:
        fim = self._janela()
        for i in range(self._cursor, min(fim + 1, len(self._trilha))):
            etapa = self._trilha[i]
            if (etapa.capitulo, etapa.ord) in self._falhadas:
                continue
            if not self.em_cache(etapa):
                # Preparando o livro inteiro NAO ha feeder, e o cursor deixa de
                # significar "onde ele esta ouvindo" pra significar "ate onde ja
                # esta resolvido". Avancar torna a varredura LINEAR: sem isto,
                # depois de sintetizar a frase N a volta seguinte reexamina
                # 0..N — e `em_cache` abre o indice do capitulo —, o que da um
                # custo quadratico em NUMERO DE ARQUIVOS ABERTOS. Medido: 0,33
                # frase/s num livro de 124 frases (3 s por frase, com RTF 0,29
                # medido no M4 devendo dar ~1,2 s).
                if self._livro_inteiro:
                    self._cursor = i
                return etapa
        return None

    def _trabalhar(self) -> None:
        while not self._parar.is_set():
            espera = ESPERA_OCIOSA_S
            try:
                espera = self._uma_volta()
            except TTSIndisponivel as exc:
                log.warning("pre-render desligado: %s", exc)
                self.estado = "sem TTS"
                return
            except Exception:  # noqa: BLE001 - o worker nunca derruba o player
                log.exception("erro no pre-render")
            if self._parar.wait(espera):
                return

    def _uma_volta(self) -> float:
        """Uma iteracao do worker. Devolve quanto dormir depois."""
        if not self.ligado:
            self.estado = "so streaming" if self._cfg.ativo else "desligado"
            return ESPERA_OCIOSA_S

        if self._urgente.is_set():
            # O feeder esta esperando audio. Nao pego frase nova.
            self.estado = "cedendo ao feeder"
            return ESPERA_ATIVA_S

        self.cpu = self._medidor.ler()
        if self.cpu > self._cfg.pausar_se_cpu_acima_de:
            self.estado = f"pausado (CPU {self.cpu:.0f}%)"
            return ESPERA_OCIOSA_S

        agora = time.monotonic()
        etapa = self._proxima_pendente()

        # Ocioso -> consolida agora. Ocupado -> consolida no relogio, pra que um
        # capitulo que fechou nao espere o livro inteiro pela camada B.
        if etapa is None or agora >= self._proxima_consolidacao:
            self._proxima_consolidacao = agora + INTERVALO_CONSOLIDA_S
            if self._consolidar_um_mp3():
                return ESPERA_ATIVA_S

        if etapa is not None:
            self.em_dia.clear()
            self.estado = f"cap. {etapa.capitulo + 1}, frase {etapa.ord}"
            self.obter(etapa)
            return ESPERA_ATIVA_S

        # Chegar aqui significa tambem que a camada B esta em dia: a
        # consolidacao acima roda ANTES, e enquanto escreve MP3 ela volta por
        # `ESPERA_ATIVA_S` sem passar por esta linha.
        self.em_dia.set()
        self.estado = "em dia"
        return ESPERA_OCIOSA_S

    # -- camada B ----------------------------------------------------------- #
    def _consolidar_um_mp3(self) -> bool:
        """Escreve o MP3 de UM capitulo ja completo. True se escreveu algum.

        Um por volta de proposito: e trabalho de fundo, e um capitulo de 25 min
        leva alguns segundos de codec que nao devem sair na frente do throttle
        de CPU.

        O `.pcm` **fica**. Quem decide descartar a camada A e a poda por
        `limite_gb`, e a primeira passada dela e exatamente "PCM de capitulo que
        ja tem MP3" (§5 do PLANO): descartar aqui tiraria o seek por frase de um
        capitulo que ele ainda pode querer reouvir nesta sessao.
        """
        for cap in self._capitulos_a_conferir():
            if self._cache.tem_mp3(cap):
                continue
            passos = self._trilha.passos(cap)
            if not passos or not self._completo(cap, passos):
                continue
            self.estado = f"montando o MP3 do cap. {cap + 1}"
            self._cache.escrever_mp3(cap, passos)
            self.mp3_escritos += 1
            return True
        return False

    def _capitulos_a_conferir(self) -> list[int]:
        """Quais capitulos podem ter fechado. Inclui o que acabamos de DEIXAR.

        Um capitulo so fica completo depois que o cursor passou por ele, entao
        olhar so da posicao pra frente nunca acha o que acabou de fechar — foi o
        que aconteceu num teste de ponta a ponta: o capitulo 1 ficou sem MP3
        justamente por ja estar pronto. Um passo pra tras basta e mantem o custo
        limitado (nao varre o livro de 10 h a cada 5 s).
        """
        caps = self._trilha.capitulos
        if not caps or not self._trilha:
            return []
        atual = self._trilha[min(self._cursor, len(self._trilha) - 1)].capitulo
        try:
            i = caps.index(atual)
        except ValueError:  # pragma: no cover
            return list(caps)
        fim = min(len(caps) - 1, i + max(0, self._cfg.capitulos_a_frente))
        return list(caps[max(0, i - 1) : fim + 1])

    def _completo(self, capitulo: int, passos: list[Passo]) -> bool:
        with self._lock_arquivo:
            escrita = self._escrita(capitulo)
            return all(
                escrita.ja_tem(p.ord) or (capitulo, p.ord) in self._falhadas for p in passos
            )

    # -- fim ---------------------------------------------------------------- #
    def fechar(self) -> None:
        """Para o worker, fecha os arquivos e solta os modelos. Idempotente."""
        self._parar.set()
        if self._worker is not None:
            self._worker.join(timeout=ESPERA_OCIOSA_S + 2.0)
            self._worker = None
        with self._lock_arquivo:
            for escrita in self._escritas.values():
                escrita.fechar()
            self._escritas.clear()
        self._sint.fechar()
        self.estado = "parado"

    def __enter__(self) -> Renderizador:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.fechar()
