"""CLI do A.Idio Book.

Cada subcomando abaixo e o criterio de verificacao de um marco — a CLI existe
para que todo marco rode e seja testavel sozinho, antes de existir UI. Ver §11
do PLANO.md.

Estado: `scan` (M2), `dump` (M3) e `render` (M4) implementados. Os demais sao
esqueleto: registrados, com `--help` funcionando, e falhando com a mensagem de a
qual marco pertencem.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from aidiobook import logging_setup, paths

# So a tupla: o `classifier` nao importa nada pesado (o PyMuPDF entra sob demanda),
# e repetir a lista de classes aqui a mao ja deixou a CLI sem a `ilegivel`.
from aidiobook.library.classifier import CLASSES
from aidiobook.settings import VELOCIDADES, load_config

if TYPE_CHECKING:  # pragma: no cover
    # So anotacao. Importar de verdade aqui puxaria PyMuPDF e numpy para dentro
    # de `--help`, e a CLI tem que responder rapido pra qualquer subcomando.
    from rich.console import Console

    from aidiobook.player.engine import Player

# Ordem dos marcos e o que cada subcomando prova.
_MARCOS = {
    "scan": ("M2", "varre as pastas de livros e classifica (prosa/scan/imagem/tecnico)"),
    "dump": ("M3", "imprime o texto extraido e limpo de um capitulo (cacar 'pagina 47', palavra partida)"),
    "render": ("M4", "sintetiza um capitulo pro cache de audio / MP3 e mede o RTF"),
    "play": ("M5", "player headless interativo (p=pause n/b=frase s=seek +/-=velocidade)"),
    "ui": ("M6", "abre a janela pywebview (FastAPI + WebSocket em 127.0.0.1)"),
    "export": ("M7", "exporta capitulo ou livro inteiro pra MP3"),
    "ocr": ("M8", "roda OCR num livro classificado como scan (exige o modulo OCR instalado)"),
}

_IMPLEMENTADOS = {"scan", "dump", "render", "play", "ui"}


def _nao_implementado(cmd: str) -> int:
    marco, o_que = _MARCOS[cmd]
    print(f"[{cmd}] ainda nao implementado — pertence ao {marco}: {o_que}")
    print("Este subcomando ainda nao existe nesta versao.")
    return 1


# --------------------------------------------------------------------------- #
#  scan (M2)
# --------------------------------------------------------------------------- #
def _cmd_scan(args: argparse.Namespace) -> int:
    from rich.console import Console
    from rich.table import Table

    from aidiobook.library import classifier
    from aidiobook.library.catalog import Catalogo
    from aidiobook.library.scanner import escanear

    console = Console()
    cfg = load_config()
    bib = cfg.app.biblioteca

    # --pasta sobrepoe o YAML por completo (nao soma): "escanear SO isto" e o
    # uso real da flag, e somar tornaria impossivel testar uma pasta isolada.
    raizes = [Path(p) for p in (args.pasta or bib.pastas)]
    if not raizes:
        console.print(
            "[red]Nenhuma pasta de livros configurada.[/red] "
            "Use [bold]--pasta CAMINHO[/bold] ou preencha "
            "[bold]biblioteca.pastas[/bold] em config/app.yaml."
        )
        return 2

    faltando = [r for r in raizes if not r.is_dir()]
    for r in faltando:
        console.print(f"[yellow]aviso:[/yellow] pasta inacessivel, sera pulada: {r}")
    if len(faltando) == len(raizes):
        console.print("[red]Nenhuma das pastas existe.[/red] Nada a fazer.")
        return 2

    ignorar = [] if args.sem_ignorar else bib.ignorar
    console.print(
        f"Varrendo {len(raizes)} pasta(s) · extensoes {' '.join(bib.extensoes)} · "
        f"{len(ignorar)} padrao(oes) ignorado(s)"
        + ("" if args.incremental else " · [bold]reanalisando tudo[/bold]")
    )

    with Catalogo(args.banco) as catalogo:
        from rich.progress import BarColumn, Progress, TextColumn, TimeElapsedColumn

        with Progress(
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            TextColumn("{task.completed}/{task.total}"),
            TimeElapsedColumn(),
            console=console,
            transient=True,
        ) as barra:
            tarefa = barra.add_task("analisando", total=1)

            def _passo(feito: int, total: int, caminho: Path) -> None:
                barra.update(tarefa, completed=feito, total=total, description=caminho.name[:40])

            res = escanear(
                catalogo,
                raizes,
                extensoes=bib.extensoes,
                ignorar=ignorar,
                incremental=args.incremental,
                progresso=_passo,
            )

        console.print(
            f"\n[bold]{res.encontrados}[/bold] arquivos candidatos em "
            f"[bold]{res.segundos_varredura:.1f}s[/bold] de varredura · "
            f"{res.analisados} analisados em {res.segundos_analise:.1f}s"
        )
        detalhe = [f"{res.novos} novos", f"{res.atualizados} atualizados"]
        if res.movidos:
            detalhe.append(f"{res.movidos} movidos/renomeados")
        if res.duplicados:
            detalhe.append(f"{res.duplicados} copias duplicadas")
        if res.inalterados:
            detalhe.append(f"{res.inalterados} inalterados")
        if res.ausentes:
            detalhe.append(f"[yellow]{res.ausentes} sumiram[/yellow]")
        if res.falhas:
            detalhe.append(f"[red]{res.falhas} falharam[/red]")
        console.print("  " + " · ".join(detalhe))

        tabela = Table(title="Classificacao", title_justify="left")
        tabela.add_column("classe")
        tabela.add_column("livros", justify="right")
        tabela.add_column("o que a UI faz")
        o_que = {
            "prosa": "aparece normal",
            "tecnico": "aparece com aviso de formulas/figuras",
            "scan": "aparece etiquetado 'precisa de OCR' (M8)",
            "imagem": "oculto por padrao (artbook/HQ)",
            "ilegivel": "oculto por padrao; ao abrir, explica que o PDF nao tem letras",
            "desconhecido": "oculto por padrao",
        }
        for classe, n in res.por_classe.items():
            marca = "[green]" if classe in classifier.NARRAVEIS else ""
            fim = "[/green]" if marca else ""
            tabela.add_row(f"{marca}{classe}{fim}", str(n), o_que.get(classe, ""))
        console.print(tabela)

        narraveis = sum(res.por_classe.get(c, 0) for c in classifier.NARRAVEIS)
        console.print(f"[green]{narraveis}[/green] livros narraveis de {res.encontrados} arquivos.")

        if args.listar:
            classes = args.classe or list(classifier.NARRAVEIS)
            livros = catalogo.listar(classes, limite=args.listar)
            lista = Table(title=f"\n{'/'.join(classes)} (ate {args.listar})", title_justify="left")
            lista.add_column("titulo", max_width=46)
            lista.add_column("autor", max_width=22)
            lista.add_column("pgs", justify="right")
            lista.add_column("motivo", max_width=44)
            for livro in livros:
                lista.add_row(
                    livro.titulo, livro.autor or "—", str(livro.paginas or "—"), livro.motivo
                )
            console.print(lista)

        console.print(f"\ncatalogo: {catalogo.caminho}")

    return 0


# --------------------------------------------------------------------------- #
#  dump (M3) — o criterio de verificacao do ingest
# --------------------------------------------------------------------------- #
def _cmd_dump(args: argparse.Namespace) -> int:
    """Imprime o texto extraido e limpo, pra CACAR DEFEITO com os olhos.

    O criterio do M3 (§11 do PLANO) e ler esta saida procurando "pagina 47" no
    meio da frase, palavra partida por hifen e frase picada em pedaco. Por isso
    a saida mostra a frase **uma por linha** e imprime o diagnostico do cleaner:
    heuristica sem contador visivel e heuristica que ninguem audita.
    """
    import time

    from rich.console import Console
    from rich.table import Table

    from aidiobook.ingest import registry
    from aidiobook.ingest.normalize import carregar_pronuncias
    from aidiobook.paths import recurso

    console = Console()
    caminho = Path(args.arquivo)
    if not caminho.is_file():
        console.print(f"[red]arquivo nao encontrado:[/red] {caminho}")
        return 2

    cfg = load_config()
    pronuncias = carregar_pronuncias(str(recurso(cfg.voz.pronuncias_arquivo)))

    console.print(f"lendo [bold]{caminho.name}[/bold]…")
    inicio = time.perf_counter()
    doc = registry.abrir(
        caminho,
        classe=args.classe or "",
        usar_cache=False,  # o dump existe pra ver o parser de agora, nao o de ontem
        pronuncias=pronuncias,
    )
    decorrido = time.perf_counter() - inicio

    if doc is None:
        console.print("[red]nenhum leitor disponivel para esta extensao.[/red]")
        return 2
    if not doc.chapters:
        console.print(
            "[yellow]nenhum texto extraido.[/yellow] Se este livro foi classificado "
            "como [bold]scan[/bold], e o esperado: ele nao tem camada de texto e "
            "precisa do modulo de OCR (M8)."
        )
        return 1

    console.print(
        f"[bold]{doc.title}[/bold]"
        + (f" — {doc.author}" if doc.author else "")
        + f"\nidioma do livro: [bold]{doc.lang_prior}[/bold] · "
        f"{len(doc.chapters)} capitulos · {doc.n_sentences} frases · "
        f"parseado em {decorrido:.1f}s"
    )

    if doc.diagnostico:
        diag = Table(title="\nO que o cleaner comeu", title_justify="left")
        diag.add_column("heuristica")
        diag.add_column("linhas", justify="right")
        for chave, valor in sorted(doc.diagnostico.items()):
            diag.add_row(chave.replace("_", " "), str(valor))
        console.print(diag)

    if args.capitulos:
        lista = Table(title="\nCapitulos", title_justify="left")
        lista.add_column("#", justify="right")
        lista.add_column("titulo", max_width=60)
        lista.add_column("frases", justify="right")
        for cap in doc.chapters:
            # +1: `Chapter.idx` e indice (0-based, e assim que ele endereca o
            # cache), mas o que se digita e `--cap 1`. Listar o indice cru fazia
            # quem lesse "3" na lista e digitasse `--cap 3` pegar o quarto.
            lista.add_row(str(cap.idx + 1), cap.title, str(cap.n_sentences))
        console.print(lista)
        return 0

    indice = args.cap - 1  # --cap e 1-based pra quem digita
    if not 0 <= indice < len(doc.chapters):
        console.print(
            f"[red]capitulo {args.cap} nao existe[/red] "
            f"(o livro tem {len(doc.chapters)}). Use --capitulos pra ver a lista."
        )
        return 2

    cap = doc.chapters[indice]
    console.print(f"\n[bold]— capitulo {cap.idx + 1}: {cap.title} —[/bold]\n")
    mostradas = 0
    for bloco in cap.blocks:
        if bloco.kind == "heading":
            console.print(f"[bold cyan]## {bloco.text}[/bold cyan]")
            continue
        if bloco.kind == "caption":
            # Marcado, nao escondido: e justamente o que se quer conferir —
            # `pular_legendas` vai calar estes blocos na narracao.
            console.print(f"[dim](caption p.{bloco.pagina + 1}) {bloco.text}[/dim]")
            continue
        for frase in bloco.sentences:
            marca = "" if frase.lang == doc.lang_prior else f"[yellow][{frase.lang}][/yellow] "
            console.print(f"{marca}{frase.text}")
            if args.fala and frase.speech != frase.text:
                console.print(f"   [dim]fala:[/dim] [green]{frase.speech}[/green]")
            mostradas += 1
            if args.limite and mostradas >= args.limite:
                console.print(f"\n[dim]… cortado em {args.limite} frases (--limite)[/dim]")
                return 0
        console.print()

    return 0


# --------------------------------------------------------------------------- #
#  render (M4) — o criterio de verificacao do TTS
# --------------------------------------------------------------------------- #
def _cmd_render(args: argparse.Namespace) -> int:
    """Sintetiza um capitulo pro cache e monta o MP3 — e MEDE.

    O criterio do M4 (§11 do PLANO) tem duas metades e as duas importam:
    **escutar o capitulo inteiro** (a voz e o requisito no. 1) e **conferir no
    Gerenciador de Tarefas** que o processo nao tomou a maquina. Por isso a
    saida traz RTF, pico de RAM e quantos nucleos foram usados de fato: e este
    numero que decide se `provider: dml` vale existir ligado.
    """
    import time

    from rich.console import Console
    from rich.progress import BarColumn, Progress, TextColumn, TimeElapsedColumn
    from rich.table import Table

    console = Console()
    caminho = Path(args.arquivo)
    if not caminho.is_file():
        console.print(f"[red]arquivo nao encontrado:[/red] {caminho}")
        return 2

    cfg = load_config()
    inf = cfg.desempenho.inferencia

    # ANTES de qualquer import que puxe onnxruntime — algumas builds so leem
    # OMP_NUM_THREADS no import e depois e tarde. Ver tts/resources.py.
    from aidiobook.tts import resources

    resources.fixar_ambiente(inf.threads)
    baixou = resources.aplicar_prioridade(inf.prioridade)

    import psutil

    from aidiobook.ingest import registry as ingest
    from aidiobook.ingest.normalize import carregar_pronuncias
    from aidiobook.library.scanner import book_id as calcular_book_id
    from aidiobook.paths import recurso
    from aidiobook.player import position
    from aidiobook.player.audiocache import CacheDeAudio
    from aidiobook.tts import registry as tts
    from aidiobook.tts.base import TTSIndisponivel, aparar_silencio

    log = logging.getLogger(__name__)

    # -- 1. texto ----------------------------------------------------------- #
    bid = calcular_book_id(caminho)
    pronuncias = carregar_pronuncias(str(recurso(cfg.voz.pronuncias_arquivo)))
    console.print(f"lendo [bold]{caminho.name}[/bold]…")
    doc = ingest.abrir(caminho, book_id=bid, pronuncias=pronuncias)
    if doc is None or not doc.chapters:
        console.print(
            "[red]nenhum texto extraido.[/red] Se este livro e um [bold]scan[/bold], "
            "ele precisa do modulo de OCR (M8)."
        )
        return 2

    indice = args.cap - 1
    if not 0 <= indice < len(doc.chapters):
        console.print(
            f"[red]capitulo {args.cap} nao existe[/red] (o livro tem {len(doc.chapters)}). "
            "Use `dump --capitulos` pra ver a lista."
        )
        return 2
    cap = doc.chapters[indice]

    # A MESMA trilha que o player usa (`player/position.py`): se o render
    # decidisse pausa e legenda por conta propria, o MP3 e o app tocariam
    # coisas diferentes — e a divergencia so apareceria no ouvido.
    etapas = position.montar(doc, cfg.app.leitor).do_capitulo(cap.idx)
    if args.limite:
        etapas = etapas[: args.limite]
    if not etapas:
        console.print("[yellow]capitulo sem nada narravel.[/yellow]")
        return 1

    # -- 2. voz ------------------------------------------------------------- #
    vozes = {doc.lang_prior: args.voz} if args.voz else None
    sint = tts.Sintetizador(
        cfg,
        idioma_principal=doc.lang_prior,
        velocidade=args.velocidade,
        vozes=vozes,
    )
    idiomas = sorted({e.frase.lang for e in etapas})
    perfil = sint.perfil(idiomas)

    raiz = Path(args.saida) if args.saida else None
    cache = CacheDeAudio(
        bid,
        chave_perfil=perfil.chave(),
        sample_rate=perfil.sample_rate,
        parser_versao=doc.parser_version,
        raiz=raiz,
        descricao={"titulo": doc.title, "perfil": perfil.como_dict()},
    )
    pausas = {
        "frase": cfg.app.leitor.pausa_entre_frases_ms,
        "paragrafo": cfg.app.leitor.pausa_entre_paragrafos_ms,
    }
    cache.preparar(pausas=pausas)

    console.print(
        f"[bold]{doc.title}[/bold] · cap. {cap.idx + 1}: {cap.title}\n"
        f"{len(etapas)} frases · {perfil.rotulo()} · {perfil.sample_rate} Hz\n"
        f"{resources.descricao_do_ambiente(inf.provider, inf.threads)} · "
        f"prioridade {'below_normal' if baixou else inf.prioridade}"
    )
    console.print(f"[dim]cache: {cache.caminho}[/dim]")

    # -- 3. sintese --------------------------------------------------------- #
    proc = psutil.Process()
    feitas = reaproveitadas = falhas = 0
    segundos_audio = 0.0

    try:
        with (
            sint,
            resources.PicoDeRAM() as pico,
            cache.abrir_capitulo(cap.idx) as escrita,
        ):
            cpu_antes = proc.cpu_times()
            relogio = time.perf_counter()

            with Progress(
                TextColumn("[progress.description]{task.description}"),
                BarColumn(),
                TextColumn("{task.completed}/{task.total}"),
                TimeElapsedColumn(),
                console=console,
                transient=True,
            ) as barra:
                tarefa = barra.add_task("sintetizando", total=len(etapas))
                for etapa in etapas:
                    barra.update(tarefa, advance=1, description=etapa.frase.text[:38])

                    if escrita.ja_tem(etapa.ord) and not args.forcar:
                        # Retomada: `render` interrompido no meio nao recomeca
                        # do zero. Num livro a RTF 0,63 isso e a diferenca
                        # entre reabrir e re-sintetizar 20 min de audio.
                        reaproveitadas += 1
                        segundos_audio += escrita.indice.trechos[etapa.ord].n / cache.sample_rate
                        continue

                    try:
                        fala = sint.falar(etapa.frase.speech, idioma=etapa.frase.lang)
                    except TTSIndisponivel:
                        raise
                    except Exception:  # noqa: BLE001 - uma frase ruim nao mata o capitulo
                        log.exception("falha ao sintetizar a frase %d", etapa.ord)
                        falhas += 1
                        continue

                    audio = aparar_silencio(fala.audio)
                    escrita.gravar(etapa.ord, audio)
                    feitas += 1
                    segundos_audio += len(audio) / cache.sample_rate

            decorrido = time.perf_counter() - relogio
            cpu_depois = proc.cpu_times()
    except TTSIndisponivel as exc:
        console.print(f"[red]TTS indisponivel:[/red] {exc}")
        return 3

    cpu_s = (cpu_depois.user - cpu_antes.user) + (cpu_depois.system - cpu_antes.system)
    sintetizado_s = decorrido if feitas else 0.0

    # -- 4. MP3 ------------------------------------------------------------- #
    destino = None
    if not args.sem_mp3:
        console.print("montando o MP3…")
        destino = cache.escrever_mp3(cap.idx, [e.passo() for e in etapas])

    # -- 5. o relatorio, que E o criterio do marco -------------------------- #
    tabela = Table(title="\nMedicao", title_justify="left")
    tabela.add_column("o que")
    tabela.add_column("valor", justify="right")
    tabela.add_column("por que importa", max_width=52)

    audio_min = segundos_audio / 60
    tabela.add_row("audio gerado", f"{audio_min:.1f} min", "o capitulo inteiro, pra escutar")
    tabela.add_row("frases", f"{feitas} novas", f"{reaproveitadas} vindas do cache, {falhas} falhas")
    if feitas:
        rtf = sintetizado_s / max(segundos_audio, 1e-9)
        tabela.add_row(
            "RTF",
            f"{rtf:.3f}",
            "segundos de relogio por segundo de audio. Abaixo de 1,0 sintetiza "
            "mais rapido do que toca",
        )
        tabela.add_row(
            "folga pra tocar",
            f"{1 / rtf:.2f}x" if rtf else "—",
            "abaixo de ~1,5x nao sobra pra pre-renderizar com o Blender aberto",
        )
        tabela.add_row(
            "nucleos usados",
            f"{cpu_s / max(decorrido, 1e-9):.2f}",
            f"o teto configurado e {inf.threads} de "
            f"{psutil.cpu_count(logical=True)} — restricao no. 2",
        )
    tabela.add_row(
        "RAM (pico)", f"+{pico.acima_da_base_mb:.0f} MB", "acima da linha de base do processo"
    )
    if destino:
        tabela.add_row(
            "MP3", f"{destino.stat().st_size / 1024 / 1024:.1f} MB", "camada duravel = o export"
        )
    console.print(tabela)

    if destino:
        console.print(f"\n[green]escute:[/green] {destino}")
    if falhas:
        console.print(f"[yellow]{falhas} frases falharam[/yellow] — veja o log com -v")

    limite = cfg.desempenho.cache.limite_gb
    if raiz is None and limite > 0:
        from aidiobook.player import audiocache

        poda = audiocache.podar(limite)
        if poda.liberado_bytes:
            console.print(
                f"[dim]cache de audio podado: liberados "
                f"{poda.liberado_bytes / 1024**3:.1f} GB (limite {limite} GB)[/dim]"
            )

    return 0


# --------------------------------------------------------------------------- #
#  play (M5) — o criterio de verificacao do player
# --------------------------------------------------------------------------- #
class _Teclado:
    """Le UMA tecla sem Enter, sem bloquear. Context manager.

    Duas implementacoes porque a restricao no. 5 diz que o codigo e OS-agnostico
    (so o instalador e Windows). No Windows e `msvcrt`; no resto, `termios` em
    modo cbreak. Terminal sem tty (saida redirecionada pra arquivo) cai no modo
    burro e devolve string vazia pra sempre — util pra rodar `play --mudo` num
    log sem quebrar.
    """

    def __init__(self) -> None:
        self._posix = None
        self._msvcrt = None
        self._fd = None
        self._antigo = None

    def __enter__(self) -> _Teclado:
        try:
            import msvcrt

            self._msvcrt = msvcrt
            return self
        except ImportError:
            pass
        try:
            import termios
            import tty

            self._fd = sys.stdin.fileno()
            self._antigo = termios.tcgetattr(self._fd)
            tty.setcbreak(self._fd)
            self._posix = termios
        except Exception:  # noqa: BLE001 - sem tty: segue sem teclado
            self._posix = None
        return self

    def tecla(self) -> str:
        if self._msvcrt is not None:
            if self._msvcrt.kbhit():
                return self._msvcrt.getwch()
            return ""
        if self._posix is not None:
            import select

            if select.select([sys.stdin], [], [], 0)[0]:
                return sys.stdin.read(1)
        return ""

    def __exit__(self, *_exc: object) -> None:
        if self._posix is not None and self._fd is not None:
            self._posix.tcsetattr(self._fd, self._posix.TCSADRAIN, self._antigo)


_AJUDA_PLAY = (
    "[bold]espaco/p[/bold] pausa · [bold]n/b[/bold] frase · [bold],/.[/bold] capitulo · "
    "[bold]+/-[/bold] velocidade · [bold]s[/bold] ir para · [bold]q[/bold] sai"
)


def _painel_play(p: Player, cfg_prerender_ativo: bool):
    """O painel ao vivo. E ele que torna o criterio do M5 conferivel.

    "Ouvir 20 min sem clique" e "o pre-render se auto-pausa" nao se verificam de
    ouvido — se verificam olhando `underruns` continuar em 0 e o estado do
    pre-render virar "pausado (CPU 9x%)" quando ele abre o Blender.
    """
    from rich.panel import Panel
    from rich.table import Table
    from rich.text import Text

    a = p.agora()
    pre = p.prerender

    cabecalho = Table.grid(padding=(0, 2))
    cabecalho.add_column(style="bold")
    cabecalho.add_column()
    cabecalho.add_row("estado", f"{a.estado.value} · {a.velocidade:.2f}x")
    cabecalho.add_row(
        "capitulo", f"{a.capitulo_humano}. {a.titulo_capitulo}"[:64] or str(a.capitulo_humano)
    )
    cabecalho.add_row(
        "posicao",
        f"frase {a.indice + 1}/{len(p.trilha)} (ord {a.pos.sentence_ord}) · "
        f"{a.percentual * 100:.1f}% · ouvindo ha {a.segundos_ouvidos / 60:.1f} min",
    )
    cabecalho.add_row(
        "buffer",
        f"{a.ring_segundos:4.1f} s adiantado · "
        + (f"[red]{a.underruns} underruns[/red]" if a.underruns else "[green]0 underrun[/green]"),
    )
    cabecalho.add_row(
        "pre-render",
        (f"{pre.estado} · {pre.sintetizadas} sintetizadas, {pre.do_cache} do cache"
         + (f", {pre.mp3_escritos} MP3" if pre.mp3_escritos else "")
         + (f" · CPU {pre.cpu:.0f}%" if pre.cpu else ""))
        if cfg_prerender_ativo
        else "desligado",
    )

    corpo = Table.grid()
    corpo.add_row(cabecalho)
    corpo.add_row("")
    corpo.add_row(Text(a.texto[:400] or "…", style="cyan"))
    corpo.add_row("")
    corpo.add_row(Text.from_markup(_AJUDA_PLAY))
    if p.erro:
        corpo.add_row(Text(p.erro, style="red"))
    return Panel(corpo, title=p.doc.title[:70], title_align="left")


def _cmd_play(args: argparse.Namespace) -> int:
    """Toca o livro de verdade — o criterio do M5 (§11 do PLANO).

    O que ele tem que provar: 20+ min seguidos sem clique nem buraco, pause e
    retomada 50x, seek pros dois lados, e o pre-render se auto-pausando quando
    ele abre o Blender. Os tres primeiros sao de ouvido; o quarto e o painel.
    """
    import time

    from rich.console import Console
    from rich.live import Live

    console = Console()
    caminho = Path(args.arquivo)
    if not caminho.is_file():
        console.print(f"[red]arquivo nao encontrado:[/red] {caminho}")
        return 2

    cfg = load_config()
    inf = cfg.desempenho.inferencia

    # ANTES de qualquer import que puxe onnxruntime. Ver tts/resources.py.
    from aidiobook.tts import resources

    resources.fixar_ambiente(inf.threads)
    baixou = resources.aplicar_prioridade(inf.prioridade)

    from aidiobook.ingest import registry as ingest
    from aidiobook.ingest.normalize import carregar_pronuncias
    from aidiobook.library.scanner import book_id as calcular_book_id
    from aidiobook.paths import recurso
    from aidiobook.player import engine as motor

    if args.sem_prerender:
        cfg.desempenho.prerender.ativo = False

    bid = calcular_book_id(caminho)
    pronuncias = carregar_pronuncias(str(recurso(cfg.voz.pronuncias_arquivo)))
    console.print(f"lendo [bold]{caminho.name}[/bold]…")
    doc = ingest.abrir(caminho, book_id=bid, pronuncias=pronuncias)
    if doc is None or not doc.chapters:
        console.print(
            "[red]nenhum texto extraido.[/red] Se este livro e um [bold]scan[/bold], "
            "ele precisa do modulo de OCR (M8)."
        )
        return 2

    dispositivo = motor.DispositivoNulo(fator=args.fator) if args.mudo else None
    p = motor.montar(
        doc,
        cfg,
        book_id=bid,
        voz=args.voz or "",
        velocidade=args.velocidade,
        raiz=Path(args.saida) if args.saida else None,
        dispositivo=dispositivo,
    )
    if p.trilha.vazia:
        console.print("[yellow]este livro nao tem nada narravel.[/yellow]")
        p.fechar()
        return 1

    inicio = 0
    if args.de is not None:
        inicio = p.trilha.indice_mais_proximo(args.de)
    elif args.cap:
        alvo = p.trilha.inicio_do_capitulo(args.cap - 1)
        if alvo is None:
            console.print(f"[red]capitulo {args.cap} nao existe ou nao tem nada narravel.[/red]")
            p.fechar()
            return 2
        inicio = alvo

    console.print(
        f"{len(p.trilha)} frases · {len(doc.chapters)} capitulos · {p.sample_rate} Hz · "
        f"ring de {cfg.desempenho.audio.ring_segundos} s\n"
        f"{resources.descricao_do_ambiente(inf.provider, inf.threads)} · "
        f"prioridade {'below_normal' if baixou else inf.prioridade}"
        + ("\n[yellow]--mudo:[/yellow] nada sai no alto-falante" if args.mudo else "")
    )
    console.print(f"[dim]cache: {p.prerender.cache.caminho}[/dim]\n")

    codigo = 0
    with resources.PicoDeRAM() as pico:
        p.tocar(de_indice=inicio)
        try:
            with _Teclado() as teclado, Live(console=console, refresh_per_second=8) as live:
                while p.estado is not motor.Estado.STOPPED:
                    live.update(_painel_play(p, cfg.desempenho.prerender.ativo))
                    tecla = teclado.tecla()
                    if not tecla:
                        time.sleep(0.08)
                        continue
                    if tecla in ("q", "\x1b", "\x03"):
                        break
                    if tecla == "s":
                        live.stop()
                        codigo = _ir_para(console, p)
                        live.start()
                        continue
                    _atalho(p, tecla)
                live.update(_painel_play(p, cfg.desempenho.prerender.ativo))
        except KeyboardInterrupt:
            pass
        finally:
            p.fechar()

    a = p.agora()
    console.print(
        f"\nparou na frase [bold]{a.pos.sentence_ord}[/bold] "
        f"(cap. {a.capitulo_humano}, {a.percentual * 100:.1f}%) · "
        f"{a.segundos_ouvidos / 60:.1f} min ouvidos · "
        f"{p.prerender.sintetizadas} frases sintetizadas, {p.prerender.do_cache} do cache · "
        f"RAM +{pico.acima_da_base_mb:.0f} MB"
    )
    if a.underruns:
        console.print(
            f"[red]{a.underruns} underruns[/red] — o feeder nao acompanhou o alto-falante. "
            "Rode com -v e veja o log; e o defeito que o M5 existe pra nao ter."
        )
    else:
        console.print("[green]0 underruns[/green] — nenhum buraco no audio.")
    if p.erro:
        console.print(f"[red]{p.erro}[/red]")
        return 3
    return codigo


def _atalho(p: Player, tecla: str) -> None:
    """Uma tecla -> uma acao. Separado pra ser testavel sem terminal."""
    acoes = {
        " ": p.alternar_pausa,
        "p": p.alternar_pausa,
        "n": p.proxima_frase,
        "b": p.frase_anterior,
        ".": p.proximo_capitulo,
        ",": p.capitulo_anterior,
        "+": lambda: p.acelerar(1),
        "=": lambda: p.acelerar(1),
        "-": lambda: p.acelerar(-1),
        "_": lambda: p.acelerar(-1),
    }
    acao = acoes.get(tecla)
    if acao is not None:
        acao()


def _ir_para(console: Console, p: Player) -> int:
    """O `s` de seek: pergunta um `ord` e pula pra ele.

    Pergunta em linha normal (o `Live` sai de cena antes) porque digitar numero
    em modo cbreak seria reimplementar readline a troco de nada.
    """
    a = p.agora()
    try:
        resposta = console.input(
            f"ir para qual frase (ord)? [atual: {a.pos.sentence_ord}, "
            f"0..{p.trilha[len(p.trilha) - 1].ord}] "
        ).strip()
    except (EOFError, KeyboardInterrupt):
        return 0
    if not resposta:
        return 0
    try:
        p.ir_para_ord(int(resposta))
    except ValueError:
        console.print("[yellow]numero invalido — nada mudou.[/yellow]")
    return 0


# --------------------------------------------------------------------------- #
#  Parser
# --------------------------------------------------------------------------- #
def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="aidiobook",
        description="A.Idio Book — audiobook player offline com TTS local.",
    )
    p.add_argument("-v", "--verboso", action="store_true", help="log em nivel DEBUG")
    subs = p.add_subparsers(dest="cmd", metavar="comando")

    for nome, (marco, o_que) in _MARCOS.items():
        sp = subs.add_parser(nome, help=f"[{marco}] {o_que}")
        if nome in {"dump", "render", "play", "export", "ocr"}:
            sp.add_argument("arquivo", help="caminho do livro (.pdf/.epub/.txt)")
        if nome in {"dump", "render", "export"}:
            sp.add_argument("--cap", type=int, default=1, help="indice do capitulo (default: 1)")
        if nome == "play":
            sp.add_argument(
                "--cap", type=int, help="comeca neste capitulo (1-based; default: do inicio)"
            )

        if nome == "dump":
            sp.add_argument(
                "--capitulos",
                action="store_true",
                help="so lista os capitulos com a contagem de frases, sem imprimir texto",
            )
            sp.add_argument(
                "--limite",
                type=int,
                metavar="N",
                help="para depois de N frases (util em livro de 1.300 paginas)",
            )
            sp.add_argument(
                "--fala",
                action="store_true",
                help="mostra tambem o texto NORMALIZADO que vai pro TTS, quando diferir "
                "do texto exibido (numero por extenso, abreviacao expandida)",
            )
            sp.add_argument(
                "--classe",
                choices=list(CLASSES),
                help="veredito do M2. So muda a ordem dos leitores (scan tenta o OCR "
                "primeiro); nao impede a leitura de nada.",
            )

        if nome == "render":
            sp.add_argument(
                "--voz",
                metavar="NOME",
                help="sobrepoe a voz do idioma principal do livro. Aceita voz fora do "
                "catalogo (pra avaliar uma nova), mas avisa: fora do catalogo "
                "significa que ela nao passou pelo bake-off do M1.",
            )
            sp.add_argument(
                "--velocidade",
                type=float,
                metavar="X",
                help=f"sobrepoe a velocidade de todos os idiomas. Passos da UI: "
                f"{', '.join(str(v) for v in VELOCIDADES)}",
            )
            sp.add_argument(
                "--limite",
                type=int,
                metavar="N",
                help="para depois de N frases (pra medir RTF sem esperar o capitulo)",
            )
            sp.add_argument(
                "--forcar",
                action="store_true",
                help="re-sintetiza mesmo o que ja esta no cache de audio",
            )
            sp.add_argument(
                "--sem-mp3",
                action="store_true",
                help="so grava os shards PCM (camada A), sem montar o MP3",
            )
            sp.add_argument(
                "--saida",
                metavar="DIR",
                help="raiz alternativa do cache de audio (default: "
                "%%LOCALAPPDATA%%\\A.Idio Book\\cache\\audio). Com --saida a poda "
                "por limite_gb nao roda: a pasta e sua.",
            )

        if nome == "play":
            sp.add_argument("--voz", metavar="NOME", help="sobrepoe a voz do idioma principal")
            sp.add_argument(
                "--velocidade",
                type=float,
                metavar="X",
                help=f"velocidade inicial. Passos: {', '.join(str(v) for v in VELOCIDADES)} "
                "(+/- durante a leitura andam nesta escala)",
            )
            sp.add_argument(
                "--de", type=int, metavar="ORD", help="comeca nesta frase (o `ord` global)"
            )
            sp.add_argument(
                "--sem-prerender",
                action="store_true",
                help="desliga o worker de pre-render. Serve pra medir o pior caso: "
                "so o feeder sintetizando em tempo real, sem nada adiantado.",
            )
            sp.add_argument(
                "--mudo",
                action="store_true",
                help="nao abre a placa de som. Roda o pipeline inteiro (sintese, cache, "
                "ring, underruns) sem audio — e como se enche o cache de um livro ou se "
                "mede numa maquina sem saida de audio.",
            )
            sp.add_argument(
                "--fator",
                type=float,
                default=1.0,
                metavar="X",
                help="so com --mudo: quantas vezes mais rapido que o tempo real consumir "
                "o buffer (default: 1.0)",
            )
            sp.add_argument(
                "--saida",
                metavar="DIR",
                help="raiz alternativa do cache de audio (default: "
                "%%LOCALAPPDATA%%\\A.Idio Book\\cache\\audio)",
            )

        if nome == "ui":
            sp.add_argument(
                "--porta",
                type=int,
                default=0,
                metavar="N",
                help="porta local (default: 0 = o sistema escolhe uma livre). "
                "So escuta em 127.0.0.1 — nada sai da maquina.",
            )
            sp.add_argument(
                "--navegador",
                action="store_true",
                help="abre no navegador padrao em vez da janela nativa. E o mesmo "
                "app na mesma URL; serve pra depurar ou se o WebView2 faltar.",
            )

        if nome == "scan":
            sp.add_argument(
                "--pasta",
                action="append",
                metavar="CAMINHO",
                help="pasta a varrer; repetivel. SOBREPOE biblioteca.pastas do config/app.yaml. "
                "Qualquer pasta serve — nada no codigo esta preso a uma em especial.",
            )
            sp.add_argument(
                "--tudo",
                dest="incremental",
                action="store_false",
                help="reanalisa todos os arquivos, ignorando o incremental",
            )
            sp.add_argument(
                "--sem-ignorar",
                action="store_true",
                help="desliga a lista `ignorar` (ela e so otimizacao; a classificacao "
                "tem que dar o mesmo resultado, so mais devagar)",
            )
            sp.add_argument("--listar", type=int, metavar="N", help="lista os N primeiros livros")
            sp.add_argument(
                "--classe",
                action="append",
                choices=list(CLASSES),
                help="filtra o --listar por classe; repetivel (default: prosa e tecnico)",
            )
            sp.add_argument(
                "--banco",
                metavar="ARQUIVO",
                help="catalogo SQLite alternativo (default: %%LOCALAPPDATA%%\\A.Idio Book)",
            )

    return p


# --------------------------------------------------------------------------- #
#  ui (M6)
# --------------------------------------------------------------------------- #
def _cmd_ui(args: argparse.Namespace) -> int:
    """Sobe o servidor local e abre a janela. E o `main.py` do dia a dia dele.

    Ordem que importa: `fixar_ambiente` ANTES de qualquer import que puxe o
    onnxruntime (ver tts/resources.py), servidor numa thread, janela na
    principal — no Windows o `webview.start()` exige a thread principal, entao
    nao da pra inverter.
    """
    from rich.console import Console

    console = Console()
    cfg = load_config()
    inf = cfg.desempenho.inferencia

    from aidiobook.tts import resources

    resources.fixar_ambiente(inf.threads)
    resources.aplicar_prioridade(inf.prioridade)

    from aidiobook.ui import janela as gui
    from aidiobook.ui.runtime import Runtime
    from aidiobook.ui.server import Servidor

    runtime = Runtime(cfg)
    controle = gui.Controle(lambda: runtime.cfg.app.janela.ao_fechar)
    servidor = Servidor(runtime, porta=args.porta, controle=controle)

    try:
        url = servidor.iniciar()
    except OSError as erro:
        console.print(f"[red]nao consegui abrir a porta local:[/red] {erro}")
        runtime.fechar()
        return 1
    # Desligado por padrao: so sobe se ele ligou "Permitir conectar o celular".
    # Falhar aqui (porta ocupada) nunca impede o app de abrir — o motivo vai
    # pra tela de Ajustes, que e onde ele liga e desliga isto.
    runtime.conexao.iniciar_se_permitido()
    # Idem: desligado por padrao, e quando ligado consulta em segundo plano.
    runtime.atualizacao.iniciar_se_permitido()

    # Sem o token nesta linha: no caminho normal (janela) ele nao precisa
    # aparecer em lugar nenhum. O fallback de navegador IMPRIME a URL inteira,
    # e ai e proposital — se o `webbrowser.open` falhar, colar a URL e a unica
    # forma de ele chegar no app.
    console.print(f"[green]A.Idio Book[/green] em http://{servidor.host}:{servidor.porta}")

    try:
        if args.navegador:
            gui._no_navegador(url)
        else:
            gui.abrir(url, controle=controle)
    finally:
        # Sempre: fechar a janela tem que parar o audio e gravar o progresso.
        servidor.parar()
        runtime.fechar()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if not args.cmd:
        # Congelado e sem argumento = ele deu duplo clique no icone. Imprimir
        # ajuda num executavel de janela nao mostra nada a ninguem: o programa
        # abriria e fecharia na cara dele, que e o unico jeito que ele tem de
        # abrir isto. Do fonte, a ajuda continua sendo a resposta certa.
        if paths.congelado():
            args = parser.parse_args(["ui"])
        else:
            parser.print_help()
            return 0

    logging_setup.configurar(logging.DEBUG if args.verboso else logging.WARNING)

    if args.cmd not in _IMPLEMENTADOS:
        return _nao_implementado(args.cmd)

    comandos = {
        "scan": _cmd_scan,
        "dump": _cmd_dump,
        "render": _cmd_render,
        "play": _cmd_play,
        "ui": _cmd_ui,
    }
    try:
        return comandos[args.cmd](args)
    except KeyboardInterrupt:
        print("\ninterrompido.", file=sys.stderr)
        return 130
