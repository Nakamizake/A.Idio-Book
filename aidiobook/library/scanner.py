"""Varredura das pastas de livros.

Com 16.213 arquivos no acervo dele, varrer ingenuamente a cada boot e
inaceitavel. Tres coisas fazem a diferenca entre segundos e minutos:

1. **`os.scandir` recursivo com poda, nao `Path.rglob`.** `rglob` desce em
   `Berserk/` e enumera 7.477 arquivos antes de alguem poder descarta-los. Aqui
   a pasta ignorada e podada **antes** de entrar.
2. **Filtro de extensao no nome, antes de qualquer `stat()`.** Os ~13.200
   `.jpg` e ~1.470 `.cbr/.cbz` morrem numa comparacao de string.
3. **Incremental por `(caminho, tamanho, mtime)`.** Arquivo inalterado nao e
   reaberto — e reabrir e o que custa caro, porque significa PyMuPDF lendo um
   PDF de uma pasta de rede.

## As pastas sao dele, nao do codigo

`varrer()` recebe as raizes como argumento. Nao existe caminho de livro
embutido em lugar nenhum do modulo: `config/app.yaml` traz um valor inicial,
`--pasta` sobrepoe na CLI e a tela de Ajustes (M6) sobrepoe na UI.

A lista `ignorar` (semeada com `Berserk*`, `Gibis`, `Artbooks`...) e
**otimizacao de velocidade, nunca requisito de correcao**: e so uma poda. Se
ele apontar o app pra uma pasta nova, sem nenhum desses nomes, o classificador
tem que chegar no mesmo veredito sozinho — so mais devagar. Nenhuma decisao
pode depender do nome da pasta.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from fnmatch import fnmatch
from pathlib import Path

from aidiobook.library import classifier
from aidiobook.library.catalog import Catalogo, Livro

log = logging.getLogger(__name__)

PEDACO = 1024 * 1024  # 1 MiB de cada ponta para o book_id


@dataclass(frozen=True)
class ArquivoEncontrado:
    caminho: Path
    tamanho: int
    mtime: float

    @property
    def ext(self) -> str:
        return self.caminho.suffix.lower()


@dataclass
class ResultadoScan:
    """O que o scan fez. As duas fases sao cronometradas separadas de proposito.

    O criterio do M2 ("varrer em segundos, nao minutos") vale pra
    `segundos_varredura`. `segundos_analise` e outra coisa: abrir centenas de
    PDFs numa pasta de rede custa minutos na primeira vez, e isso e esperado —
    da segunda em diante o incremental nao reabre quase nada.
    """

    encontrados: int = 0
    novos: int = 0
    atualizados: int = 0
    inalterados: int = 0
    movidos: int = 0
    duplicados: int = 0
    ausentes: int = 0
    falhas: int = 0
    # Raizes que nao deram pra abrir. Lista e nao contador: a tela precisa
    # DIZER qual pasta faltou — "1 pasta inacessivel" nao ajuda ninguem a
    # consertar nada, e a pasta dele e um share que cai.
    inacessiveis: list[str] = field(default_factory=list)
    por_classe: dict[str, int] = field(default_factory=dict)
    segundos_varredura: float = 0.0
    segundos_analise: float = 0.0

    @property
    def analisados(self) -> int:
        """Quantos arquivos foram realmente abertos e classificados."""
        return self.novos + self.atualizados


# --------------------------------------------------------------------------- #
#  Identidade do arquivo
# --------------------------------------------------------------------------- #
def book_id(caminho: Path, tamanho: int | None = None) -> str:
    """SHA-256 de (tamanho + 1o MiB + ultimo MiB). Identidade estavel do livro.

    Sobrevive a renomear e mover, que e o ponto inteiro: o progresso de leitura
    fica preso ao **livro**, nao ao caminho. Hashear o arquivo todo seria
    inviavel — o acervo tem PDFs de 100+ MB numa pasta de rede, e o scan
    passaria de segundos pra horas.

    O tamanho entra no hash porque dois arquivos podem coincidir nas pontas
    (mesma capa, mesma contracapa) e diferir no miolo.
    """
    tam = tamanho if tamanho is not None else caminho.stat().st_size
    h = hashlib.sha256(str(tam).encode("ascii"))
    with caminho.open("rb") as fh:
        if tam <= 2 * PEDACO:
            # Arquivo pequeno: hasheia inteiro em vez de sobrepor as pontas.
            while pedaco := fh.read(PEDACO):
                h.update(pedaco)
        else:
            h.update(fh.read(PEDACO))
            fh.seek(-PEDACO, os.SEEK_END)
            h.update(fh.read(PEDACO))
    return h.hexdigest()


# --------------------------------------------------------------------------- #
#  Varredura
# --------------------------------------------------------------------------- #
def _ignorada(nome: str, padroes: Sequence[str]) -> bool:
    alvo = nome.lower()
    return any(fnmatch(alvo, p.lower()) for p in padroes)


# `\\SERVIDOR` ou `\\SERVIDOR\` — nome de maquina sem a pasta compartilhada.
_UNC_SEM_PASTA = re.compile(r"^\\\\[^\\/]+[\\/]?$")


def explicar_pasta_ruim(raiz: str) -> str:
    """Por que esta pasta nao abriu, quando da pra saber. `""` = nao da.

    So o caso que ele caiu, porque e o unico em que a mensagem generica ENGANA:
    `\\\\SERVIDOR` parece um caminho de rede completo e nao e — falta a pasta
    compartilhada. "inexistente ou inacessivel" manda procurar o problema no
    outro computador, que e o lugar errado.
    """
    if _UNC_SEM_PASTA.match(raiz.strip()):
        nome = raiz.strip().strip("\\/")
        return (
            f" — {raiz.strip()} e o nome do computador, falta a pasta compartilhada "
            f"(algo como \\\\{nome}\\Livros)"
        )
    return ""


def _porque(raiz: object) -> str:
    return explicar_pasta_ruim(str(raiz))


def _e_pasta(caminho: Path) -> bool:
    """`is_dir()` que nao levanta com o share dele fora do ar.

    Mesmo motivo do `_e_arquivo` da UI: `is_dir()` engole um conjunto pequeno
    de erros, e o share caido devolve `WinError 1272`, que nao esta nele. Aqui
    a excecao subiria de dentro de um gerador, no meio da varredura.
    """
    try:
        return caminho.is_dir()
    except OSError as exc:
        log.warning("nao consegui checar a pasta %s: %s", caminho, exc)
        return False


def varrer(
    raizes: Iterable[Path | str],
    *,
    extensoes: Sequence[str],
    ignorar: Sequence[str] = (),
    inacessiveis: list[str] | None = None,
) -> Iterator[ArquivoEncontrado]:
    """Percorre as raizes e emite so os arquivos candidatos a livro.

    Gerador de proposito: com 545 resultados a lista caberia na memoria, mas a
    UI (M6) quer mostrar o contador subindo enquanto varre, e um gerador da
    isso de graca.

    `inacessiveis`, quando passado, recebe as raizes que nao deram pra abrir.
    Elas sao puladas de qualquer forma — o acervo dele mora numa pasta de rede
    que vive caindo, e uma raiz fora do ar nao pode impedir as outras. O que
    mudou e que agora alguem pode CONTAR isso pra ele: antes so ia pro log, e
    a tela dizia "Pronto: 0 livros analisados" como se tudo tivesse dado certo.
    """
    exts = {e.lower() if e.startswith(".") else f".{e.lower()}" for e in extensoes}
    vistos: set[str] = set()  # raizes aninhadas nao podem render o mesmo arquivo 2x

    for raiz in raizes:
        inicio = Path(raiz)
        if not _e_pasta(inicio):
            # `raiz` e nao `inicio`: o que ele CONFIGUROU, nao o que o pathlib
            # fez com aquilo. `Path(r"\\SERVIDOR")` imprime `\SERVIDOR` — um
            # servidor sem pasta compartilhada nao e um caminho UNC valido,
            # entao a barra dobrada some na normalizacao. Ele leu `\SERVIDOR` no
            # log, comparou com o `\\SERVIDOR` que tinha digitado, e concluiu
            # (com toda razao) que o programa estava comendo uma barra.
            log.warning("pasta de livros inexistente ou inacessivel: %s%s", raiz, _porque(raiz))
            if inacessiveis is not None:
                inacessiveis.append(str(raiz))
            continue

        pilha: list[Path] = [inicio]
        while pilha:
            pasta = pilha.pop()
            try:
                with os.scandir(pasta) as entradas:
                    for entrada in entradas:
                        try:
                            if entrada.is_dir(follow_symlinks=False):
                                # Poda ANTES de descer: e isto que evita
                                # enumerar os 7.477 arquivos do Berserk.
                                if not _ignorada(entrada.name, ignorar):
                                    pilha.append(Path(entrada.path))
                                continue

                            # Extensao no NOME, antes de qualquer stat().
                            ponto = entrada.name.rfind(".")
                            if ponto < 0 or entrada.name[ponto:].lower() not in exts:
                                continue
                            # Resource fork do macOS: "._Livro.pdf" ao lado de
                            # "Livro.pdf". Nunca e livro, e o acervo dele tem 6
                            # (vieram junto do CD do Photoshop CS4).
                            if entrada.name.startswith("._"):
                                continue

                            info = entrada.stat()
                            # Arquivo de 0 byte nao e livro, e deixa-lo passar
                            # e pior que inutil: TODOS eles geram o mesmo
                            # book_id (o hash so ve tamanho e conteudo), entao
                            # colapsariam entre si como se fossem copias do
                            # mesmo livro.
                            if info.st_size == 0:
                                continue
                            chave = os.path.normcase(entrada.path)
                            if chave in vistos:
                                continue
                            vistos.add(chave)
                            yield ArquivoEncontrado(
                                Path(entrada.path), info.st_size, info.st_mtime
                            )
                        except OSError as erro:
                            log.debug("entrada ilegivel %s: %s", entrada.path, erro)
            except OSError as erro:
                # Pasta sem permissao, drive de rede que caiu no meio: registra
                # e segue. Uma pasta ruim nao pode abortar o scan inteiro.
                log.warning("pasta ilegivel %s: %s", pasta, erro)


# --------------------------------------------------------------------------- #
#  Scan completo (varredura + analise + catalogo)
# --------------------------------------------------------------------------- #
def escanear(
    catalogo: Catalogo,
    raizes: Iterable[Path | str],
    *,
    extensoes: Sequence[str],
    ignorar: Sequence[str] = (),
    incremental: bool = True,
    progresso: Callable[[int, int, Path], None] | None = None,
) -> ResultadoScan:
    """Varre, classifica o que mudou e grava no catalogo.

    `incremental=False` reanalisa tudo ("Re-escanear tudo" na UI). Mesmo com
    `incremental=True`, um livro julgado por uma versao antiga do classificador
    e reanalisado sozinho — melhorar uma heuristica nao pode exigir que ele
    saiba pedir.
    """
    raizes = [Path(r) for r in raizes]
    inicio_scan = time.time()

    t0 = time.perf_counter()
    inacessiveis: list[str] = []
    arquivos = list(
        varrer(raizes, extensoes=extensoes, ignorar=ignorar, inacessiveis=inacessiveis)
    )
    res = ResultadoScan(encontrados=len(arquivos), inacessiveis=inacessiveis)
    res.segundos_varredura = time.perf_counter() - t0

    t0 = time.perf_counter()
    for i, arq in enumerate(arquivos, start=1):
        if progresso:
            progresso(i, len(arquivos), arq.caminho)
        try:
            _processar(catalogo, arq, incremental, res)
        except Exception as erro:  # noqa: BLE001 - um arquivo ruim nao para o scan
            res.falhas += 1
            log.warning("falhou ao processar %s: %s", arq.caminho, erro, exc_info=True)
    res.segundos_analise = time.perf_counter() - t0

    # SO as raizes que deram pra abrir. Uma raiz inacessivel nao viu arquivo
    # nenhum, entao passa-la aqui marcaria como "sumido" **todo** o acervo que
    # mora nela — e a raiz dele e um share de rede que vive caindo. O sintoma
    # seria a biblioteca esvaziando sozinha por ele ter mandado procurar livros
    # com o PC do lado desligado, sem nada na tela ligando uma coisa a outra.
    varridas = [r for r in raizes if str(r) not in set(res.inacessiveis)]
    res.ausentes = catalogo.marcar_ausentes(varridas, inicio_scan)
    res.por_classe = catalogo.contar_por_classe()
    return res


def _intacto(anterior: Livro | None, arq: ArquivoEncontrado) -> bool:
    """O arquivo e o mesmo de antes E foi julgado pela versao atual das regras?"""
    return (
        anterior is not None
        and anterior.tamanho == arq.tamanho
        and abs(anterior.mtime - arq.mtime) < 1e-6
        and anterior.versao_classificador == classifier.VERSAO
    )


def _processar(
    catalogo: Catalogo, arq: ArquivoEncontrado, incremental: bool, res: ResultadoScan
) -> None:
    conhecido = catalogo.por_caminho(arq.caminho)

    if incremental and _intacto(conhecido, arq):
        assert conhecido is not None  # garantido por _intacto
        catalogo.marcar_visto(conhecido.book_id)
        res.inalterados += 1
        return

    bid = book_id(arq.caminho, arq.tamanho)
    anterior = catalogo.por_id(bid)

    if conhecido is None and anterior is not None:
        # Caminho novo com conteudo ja conhecido. Duas historias muito
        # diferentes, separadas por uma pergunta so: o original ainda existe?
        if Path(anterior.caminho) != arq.caminho and Path(anterior.caminho).exists():
            # Existe -> sao DUAS COPIAS do mesmo arquivo. O acervo dele tem
            # varias (o mesmo livro em "Ficcao" e em "Para ler"). Mostrar o
            # mesmo livro duas vezes na biblioteca e ruido; fica a primeira
            # copia vista e a outra e so contada.
            res.duplicados += 1
            return
        # Nao existe mais -> ele renomeou ou moveu o livro. Nao e um livro
        # novo: e o mesmo, com o progresso de leitura junto. Se o conteudo
        # tambem esta intacto, so corrige o caminho — reabrir 80 PDFs porque
        # ele arrumou as pastas seria trabalho a toa.
        res.movidos += 1
        if incremental and _intacto(anterior, arq):
            anterior.caminho = str(arq.caminho)
            anterior.ausente = 0
            anterior.visto_em = time.time()
            catalogo.gravar(anterior)
            return
    elif conhecido is None:
        res.novos += 1
    else:
        res.atualizados += 1

    analise = classifier.analisar(arq.caminho, arq.tamanho)
    catalogo.gravar(
        Livro(
            book_id=bid,
            caminho=str(arq.caminho),
            tamanho=arq.tamanho,
            mtime=arq.mtime,
            ext=arq.ext,
            titulo=analise.titulo,
            autor=analise.autor,
            classe=analise.veredito.classe,
            motivo=analise.veredito.motivo,
            paginas=analise.amostra.paginas_total,
            chars_pagina=round(analise.amostra.chars_por_pagina, 1),
            razao_nao_alfa=round(analise.amostra.razao_nao_alfa, 4),
            versao_classificador=classifier.VERSAO,
            ausente=0,
            visto_em=time.time(),
            criado_em=anterior.criado_em if anterior else time.time(),
        )
    )
