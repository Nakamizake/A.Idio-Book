"""Catalogo SQLite: um registro por arquivo de livro.

O que **nao** entra aqui: blocos, frases e texto de capitulo. Um romance vira
dezenas de milhares de frases; 80 livros virariam milhoes de linhas por nada.
Texto extraido mora em `cache/parse` (M3), audio em `cache/audio` (M4). O banco
guarda so o que precisa ser consultado, ordenado e filtrado: identidade,
classe, metadado e (nos proximos marcos) progresso.

Duas regras de sobrevivencia do dado dele:

1. **Arquivo que sumiu vira `ausente=1`, nunca `DELETE`.** Ele guarda livros
   num HD que nem sempre esta ligado. Apagar a linha apagaria junto o progresso
   de leitura — perder 8 horas de audiobook porque um drive estava desconectado
   e inaceitavel. Sumiu, volta: `ausente=0` e o progresso continua ali.
2. **A chave e `book_id` (conteudo), nao o caminho.** Renomear ou mover um
   livro nao cria um livro novo. Ver `scanner.book_id`.

Concorrencia: `check_same_thread=False` + `RLock`, a mesma convencao do
`lucy/memory/store.py`. A UI (M6) le do thread do FastAPI enquanto o scan
escreve do thread de trabalho.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from aidiobook.paths import arquivo_catalogo

log = logging.getLogger(__name__)

ESQUEMA = 4  # 2: progresso + marcadores (M6) · 3: capitulos lidos + concluidos · 4: ouvidas

_DDL = """
CREATE TABLE IF NOT EXISTS meta (
    chave TEXT PRIMARY KEY,
    valor TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS books (
    book_id              TEXT PRIMARY KEY,
    caminho              TEXT NOT NULL,
    tamanho              INTEGER NOT NULL DEFAULT 0,
    mtime                REAL    NOT NULL DEFAULT 0,
    ext                  TEXT    NOT NULL DEFAULT '',
    titulo               TEXT    NOT NULL DEFAULT '',
    autor                TEXT    NOT NULL DEFAULT '',
    classe               TEXT    NOT NULL DEFAULT 'desconhecido',
    motivo               TEXT    NOT NULL DEFAULT '',
    paginas              INTEGER NOT NULL DEFAULT 0,
    chars_pagina         REAL    NOT NULL DEFAULT 0,
    razao_nao_alfa       REAL    NOT NULL DEFAULT 0,
    versao_classificador INTEGER NOT NULL DEFAULT 0,
    ausente              INTEGER NOT NULL DEFAULT 0,
    visto_em             REAL    NOT NULL DEFAULT 0,
    criado_em            REAL    NOT NULL DEFAULT 0
);

-- UNICO SO ENTRE OS PRESENTES. Um livro ausente guarda o ultimo caminho onde
-- foi visto (informacao util pra dizer "estava em D:\\..."), mas isso nao pode
-- impedir que um arquivo novo ocupe aquele mesmo caminho depois. Indice unico
-- total dava `UNIQUE constraint failed` quando ele trocava um PDF por outra
-- edicao no mesmo lugar.
DROP INDEX IF EXISTS ix_books_caminho;
CREATE UNIQUE INDEX IF NOT EXISTS ix_books_caminho_vivo
    ON books(caminho) WHERE ausente = 0;
CREATE INDEX IF NOT EXISTS ix_books_classe  ON books(classe);
CREATE INDEX IF NOT EXISTS ix_books_ausente ON books(ausente);

-- Onde ele parou. UMA linha por livro: isto e "continuar de onde parou", nao
-- historico de leitura.
--
-- SEM chave estrangeira pra `books` de proposito. O `main.py play <arquivo>`
-- toca um arquivo que pode nunca ter passado por um scan, e a regra no. 1 la em
-- cima diz que progresso e a coisa que nao se perde. FK aqui trocaria "guarda
-- assim mesmo" por "recusa a gravar" — no caso exato em que ele ja ouviu.
--
-- `frase_texto` e o resgate documentado no `player/position.py`: os tres
-- indices e o `ord` viram invalidos se o parser mudar (item 15 do CLAUDE.md
-- explica por que), e o texto e o que permite reencontrar a frase depois.
CREATE TABLE IF NOT EXISTS progresso (
    book_id       TEXT PRIMARY KEY,
    capitulo_idx  INTEGER NOT NULL DEFAULT 0,
    bloco_idx     INTEGER NOT NULL DEFAULT 0,
    frase_idx     INTEGER NOT NULL DEFAULT 0,
    frase_ord     INTEGER NOT NULL DEFAULT 0,
    frase_texto   TEXT    NOT NULL DEFAULT '',
    ouvidos_s     REAL    NOT NULL DEFAULT 0,
    atualizado_em REAL    NOT NULL DEFAULT 0
);

-- Ordena o card "Continuar" da Biblioteca sem varrer a tabela.
CREATE INDEX IF NOT EXISTS ix_progresso_recente ON progresso(atualizado_em DESC);

CREATE TABLE IF NOT EXISTS marcadores (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id    TEXT NOT NULL,
    frase_ord  INTEGER NOT NULL,
    nota       TEXT NOT NULL DEFAULT '',
    criado_em  REAL NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS ix_marcadores_livro ON marcadores(book_id, frase_ord);

-- O que ele JA LEU, separado de onde ele ESTA (`progresso`). Pedido dele em
-- 2026-10-25: o usuario trocou de livro pra mostrar um defeito e depois nao
-- sabia mais onde estava — nem em que capitulo, nem se ja tinha passado por ele.
--
-- Tabelas proprias e nao colunas em `progresso` por dois motivos: `progresso` e
-- UMA linha por livro (a posicao), e "capitulos lidos" e um conjunto; e tabela
-- nova nasce do `IF NOT EXISTS` sem `ALTER`, entao o banco dele migra sozinho.
-- Sem chave estrangeira, pela mesma razao de `progresso` (ver acima).
CREATE TABLE IF NOT EXISTS capitulos_lidos (
    book_id       TEXT    NOT NULL,
    capitulo_idx  INTEGER NOT NULL,
    lido_em       REAL    NOT NULL DEFAULT 0,
    PRIMARY KEY (book_id, capitulo_idx)
);

CREATE TABLE IF NOT EXISTS concluidos (
    book_id       TEXT PRIMARY KEY,
    concluido_em  REAL NOT NULL DEFAULT 0
);

-- As frases que ele OUVIU, pra tela grifar (pedido dele em 2026-10-25: "se
-- voce pular uma parte do livro, voce sabe que pulou"). Intervalos de `ord`
-- fundidos, nao uma linha por frase: um livro de 10 h tem ~8 mil frases, e
-- ouvido de ponta a ponta isto e UMA linha. Nao decide "lido" — isso continua
-- sendo `capitulos_lidos`/`concluidos`.
CREATE TABLE IF NOT EXISTS ouvidas (
    book_id  TEXT    NOT NULL,
    de_ord   INTEGER NOT NULL,
    ate_ord  INTEGER NOT NULL,
    PRIMARY KEY (book_id, de_ord)
);
"""

_CAMPOS = (
    "book_id",
    "caminho",
    "tamanho",
    "mtime",
    "ext",
    "titulo",
    "autor",
    "classe",
    "motivo",
    "paginas",
    "chars_pagina",
    "razao_nao_alfa",
    "versao_classificador",
    "ausente",
    "visto_em",
    "criado_em",
)

_CAMPOS_PROGRESSO = (
    "book_id",
    "capitulo_idx",
    "bloco_idx",
    "frase_idx",
    "frase_ord",
    "frase_texto",
    "ouvidos_s",
    "atualizado_em",
)


@dataclass
class Livro:
    book_id: str
    caminho: str
    tamanho: int = 0
    mtime: float = 0.0
    ext: str = ""
    titulo: str = ""
    autor: str = ""
    classe: str = "desconhecido"
    motivo: str = ""
    paginas: int = 0
    chars_pagina: float = 0.0
    razao_nao_alfa: float = 0.0
    versao_classificador: int = 0
    ausente: int = 0
    visto_em: float = field(default_factory=time.time)
    criado_em: float = field(default_factory=time.time)

    @property
    def path(self) -> Path:
        return Path(self.caminho)


@dataclass
class Progresso:
    """Onde ele parou num livro.

    Campos soltos e nao um `player.Position` porque `library` **nao pode**
    importar `player` — a direcao de dependencia do projeto e
    `library -> ingest -> tts -> player -> ui`. Quem traduz `Position` nestes
    inteiros e o `ui/runtime.py`, que ja conhece os dois lados.
    """

    book_id: str
    capitulo_idx: int = 0
    bloco_idx: int = 0
    frase_idx: int = 0
    frase_ord: int = 0
    frase_texto: str = ""
    ouvidos_s: float = 0.0
    atualizado_em: float = field(default_factory=time.time)


@dataclass
class Marcador:
    id: int
    book_id: str
    frase_ord: int
    nota: str = ""
    criado_em: float = field(default_factory=time.time)


class Catalogo:
    """Acesso ao SQLite. Use como context manager ou chame `fechar()`."""

    def __init__(self, caminho: Path | str | None = None) -> None:
        self.caminho = Path(caminho) if caminho else arquivo_catalogo()
        if self.caminho.parent != self.caminho:
            self.caminho.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._con = sqlite3.connect(str(self.caminho), check_same_thread=False)
        self._con.row_factory = sqlite3.Row
        # WAL: leitor da UI nao bloqueia o escritor do scan.
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.execute("PRAGMA foreign_keys=ON")
        self._migrar()

    # -- ciclo de vida ----------------------------------------------------- #
    def _migrar(self) -> None:
        with self._lock:
            self._con.executescript(_DDL)
            atual = int(self._ler_meta("esquema", "0"))
            if atual != ESQUEMA:
                # `progresso` e `marcadores` (esquema 2) nascem do proprio _DDL,
                # que e todo `IF NOT EXISTS` — banco antigo ganha as tabelas ao
                # abrir, sem passo de migracao e sem perder `books`. O numero
                # existe pra quando a mudanca for `ALTER`, que o DDL nao cobre.
                self._escrever_meta("esquema", str(ESQUEMA))
            self._con.commit()

    def fechar(self) -> None:
        with self._lock:
            self._con.commit()
            self._con.close()

    def __enter__(self) -> Catalogo:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.fechar()

    # -- meta -------------------------------------------------------------- #
    def _ler_meta(self, chave: str, padrao: str = "") -> str:
        linha = self._con.execute("SELECT valor FROM meta WHERE chave=?", (chave,)).fetchone()
        return linha["valor"] if linha else padrao

    def _escrever_meta(self, chave: str, valor: str) -> None:
        self._con.execute(
            "INSERT INTO meta(chave,valor) VALUES(?,?) "
            "ON CONFLICT(chave) DO UPDATE SET valor=excluded.valor",
            (chave, valor),
        )

    # -- leitura ----------------------------------------------------------- #
    def por_caminho(self, caminho: Path | str) -> Livro | None:
        """O livro que ocupa este caminho. Presente ganha do ausente.

        Dois registros podem citar o mesmo caminho: um ausente (historico) e o
        que esta la agora. Quem responde e sempre o vivo.
        """
        with self._lock:
            linha = self._con.execute(
                "SELECT * FROM books WHERE caminho=? ORDER BY ausente LIMIT 1",
                (str(caminho),),
            ).fetchone()
        return _para_livro(linha)

    def por_id(self, book_id: str) -> Livro | None:
        with self._lock:
            linha = self._con.execute(
                "SELECT * FROM books WHERE book_id=?", (book_id,)
            ).fetchone()
        return _para_livro(linha)

    def listar(
        self,
        classes: Sequence[str] | None = None,
        *,
        incluir_ausentes: bool = False,
        limite: int | None = None,
    ) -> list[Livro]:
        sql = "SELECT * FROM books"
        cond: list[str] = []
        params: list[object] = []
        if classes:
            cond.append(f"classe IN ({','.join('?' * len(classes))})")
            params.extend(classes)
        if not incluir_ausentes:
            cond.append("ausente=0")
        if cond:
            sql += " WHERE " + " AND ".join(cond)
        sql += " ORDER BY titulo COLLATE NOCASE"
        if limite:
            sql += " LIMIT ?"
            params.append(limite)
        with self._lock:
            linhas = self._con.execute(sql, params).fetchall()
        return [livro for linha in linhas if (livro := _para_livro(linha))]

    def contar_por_classe(self, *, incluir_ausentes: bool = False) -> dict[str, int]:
        sql = "SELECT classe, COUNT(*) AS n FROM books"
        if not incluir_ausentes:
            sql += " WHERE ausente=0"
        sql += " GROUP BY classe ORDER BY n DESC"
        with self._lock:
            return {linha["classe"]: linha["n"] for linha in self._con.execute(sql)}

    def total(self, *, incluir_ausentes: bool = True) -> int:
        sql = "SELECT COUNT(*) AS n FROM books"
        if not incluir_ausentes:
            sql += " WHERE ausente=0"
        with self._lock:
            return int(self._con.execute(sql).fetchone()["n"])

    # -- escrita ----------------------------------------------------------- #
    def gravar(self, livro: Livro) -> None:
        """Insere ou atualiza pelo `book_id`.

        `criado_em` e preservado no update (`excluded` nao o sobrescreve): a
        data em que o livro entrou na biblioteca dele nao muda porque o arquivo
        foi movido de pasta.
        """
        valores = [getattr(livro, campo) for campo in _CAMPOS]
        atualizaveis = [c for c in _CAMPOS if c not in ("book_id", "criado_em")]
        sql = (
            f"INSERT INTO books({','.join(_CAMPOS)}) "
            f"VALUES({','.join('?' * len(_CAMPOS))}) "
            f"ON CONFLICT(book_id) DO UPDATE SET "
            + ",".join(f"{c}=excluded.{c}" for c in atualizaveis)
        )
        with self._lock:
            # Caminho tem indice UNICO: se outro book_id ja ocupa este caminho
            # (arquivo substituido por uma versao diferente), o antigo perde o
            # caminho e vira ausente em vez de derrubar o scan inteiro.
            self._con.execute(
                "UPDATE books SET ausente=1 WHERE caminho=? AND book_id<>?",
                (livro.caminho, livro.book_id),
            )
            self._con.execute(sql, valores)
            self._con.commit()

    def marcar_visto(self, book_id: str, quando: float | None = None) -> None:
        with self._lock:
            self._con.execute(
                "UPDATE books SET visto_em=?, ausente=0 WHERE book_id=?",
                (quando if quando is not None else time.time(), book_id),
            )
            self._con.commit()

    def marcar_ausentes(self, raizes: Iterable[Path | str], visto_desde: float) -> int:
        """Marca como ausente o que esta sob `raizes` e nao foi visto neste scan.

        Escopado nas raizes varridas de proposito: escanear so `D:\\Livros` nao
        pode marcar como sumido o acervo de um HD externo que nem foi olhado.
        """
        prefixos = [str(Path(r)) for r in raizes]
        if not prefixos:
            return 0
        cond = " OR ".join("caminho LIKE ? ESCAPE '\\'" for _ in prefixos)
        params: list[object] = [_prefixo_like(p) for p in prefixos]
        params.append(visto_desde)
        with self._lock:
            cur = self._con.execute(
                f"UPDATE books SET ausente=1 WHERE ausente=0 AND ({cond}) AND visto_em < ?",
                params,
            )
            self._con.commit()
            return cur.rowcount or 0

    # -- progresso --------------------------------------------------------- #
    def salvar_progresso(self, p: Progresso) -> None:
        """Grava onde ele parou. Upsert: uma linha por livro, sempre."""
        with self._lock:
            self._con.execute(
                "INSERT INTO progresso("
                "book_id,capitulo_idx,bloco_idx,frase_idx,frase_ord,frase_texto,"
                "ouvidos_s,atualizado_em) VALUES(?,?,?,?,?,?,?,?) "
                "ON CONFLICT(book_id) DO UPDATE SET "
                "capitulo_idx=excluded.capitulo_idx, bloco_idx=excluded.bloco_idx, "
                "frase_idx=excluded.frase_idx, frase_ord=excluded.frase_ord, "
                "frase_texto=excluded.frase_texto, ouvidos_s=excluded.ouvidos_s, "
                "atualizado_em=excluded.atualizado_em",
                (
                    p.book_id,
                    p.capitulo_idx,
                    p.bloco_idx,
                    p.frase_idx,
                    p.frase_ord,
                    p.frase_texto,
                    p.ouvidos_s,
                    p.atualizado_em,
                ),
            )
            self._con.commit()

    def progresso(self, book_id: str) -> Progresso | None:
        with self._lock:
            linha = self._con.execute(
                "SELECT * FROM progresso WHERE book_id=?", (book_id,)
            ).fetchone()
        return _para_progresso(linha)

    def continuar(self, limite: int = 5) -> list[tuple[Livro, Progresso]]:
        """Os livros mais recentes, pro card "Continuar" da Biblioteca.

        `JOIN` com `books` porque um progresso sem livro no catalogo existe (ver
        o comentario do DDL: `play <arquivo>` grava progresso de arquivo nao
        escaneado) e nao tem capa nem titulo pra mostrar. `ausente` NAO filtra:
        o HD dele vive desconectado, e sumir com "Continuar" toda vez que o
        drive esta fora e pior do que mostrar o item e avisar que sumiu.
        """
        with self._lock:
            linhas = self._con.execute(
                "SELECT * FROM progresso p JOIN books b USING(book_id) "
                "ORDER BY p.atualizado_em DESC LIMIT ?",
                (limite,),
            ).fetchall()
        saida = []
        for linha in linhas:
            livro, prog = _para_livro(linha), _para_progresso(linha)
            if livro and prog:
                saida.append((livro, prog))
        return saida

    # -- o que ja foi lido -------------------------------------------------- #
    def marcar_capitulo_lido(self, book_id: str, capitulo_idx: int) -> bool:
        """Registra o capitulo como lido. Devolve `True` se e a PRIMEIRA vez.

        O retorno existe pra quem chama so publicar evento quando algo mudou:
        o vigia da UI passa por aqui a cada frase final que ouve.
        """
        with self._lock:
            cur = self._con.execute(
                "INSERT OR IGNORE INTO capitulos_lidos(book_id,capitulo_idx,lido_em) VALUES(?,?,?)",
                (book_id, int(capitulo_idx), time.time()),
            )
            self._con.commit()
            return bool(cur.rowcount)

    def capitulos_lidos(self, book_id: str) -> set[int]:
        with self._lock:
            linhas = self._con.execute(
                "SELECT capitulo_idx FROM capitulos_lidos WHERE book_id=?", (book_id,)
            ).fetchall()
        return {int(linha["capitulo_idx"]) for linha in linhas}

    def marcar_concluido(self, book_id: str) -> bool:
        """Registra o livro como lido ate o fim. `True` se e a primeira vez."""
        with self._lock:
            cur = self._con.execute(
                "INSERT OR IGNORE INTO concluidos(book_id,concluido_em) VALUES(?,?)",
                (book_id, time.time()),
            )
            self._con.commit()
            return bool(cur.rowcount)

    def desmarcar_capitulo_lido(self, book_id: str, capitulo_idx: int) -> bool:
        """O "Desmarcar capitulo lido" da tela. `True` se ele estava marcado."""
        with self._lock:
            cur = self._con.execute(
                "DELETE FROM capitulos_lidos WHERE book_id=? AND capitulo_idx=?",
                (book_id, int(capitulo_idx)),
            )
            self._con.commit()
            return bool(cur.rowcount)

    def desmarcar_concluido(self, book_id: str) -> bool:
        with self._lock:
            cur = self._con.execute("DELETE FROM concluidos WHERE book_id=?", (book_id,))
            self._con.commit()
            return bool(cur.rowcount)

    def restaurar_lidos(self, book_id: str, capitulos: Iterable[int], concluido: bool) -> None:
        """Poe "o que ja foi lido" EXATAMENTE como estava — o "Desfazer" da tela.

        Desfazer "marcar o livro como lido" nao e desmarcar tudo: os capitulos
        que ele tinha ouvido antes continuam lidos. So uma foto do estado
        anterior desfaz isso, e quem guarda a foto e a tela.
        """
        with self._lock:
            self._con.execute("DELETE FROM capitulos_lidos WHERE book_id=?", (book_id,))
            agora = time.time()
            self._con.executemany(
                "INSERT INTO capitulos_lidos(book_id,capitulo_idx,lido_em) VALUES(?,?,?)",
                [(book_id, int(idx), agora) for idx in set(capitulos)],
            )
            self._con.execute("DELETE FROM concluidos WHERE book_id=?", (book_id,))
            if concluido:
                self._con.execute(
                    "INSERT INTO concluidos(book_id,concluido_em) VALUES(?,?)", (book_id, agora)
                )
            self._con.commit()

    def concluidos(self) -> set[str]:
        """Os `book_id` lidos ate o fim — pra etiqueta da Biblioteca, numa consulta."""
        with self._lock:
            return {linha["book_id"] for linha in self._con.execute("SELECT book_id FROM concluidos")}

    def com_progresso(self) -> set[str]:
        """Os `book_id` que tem posicao salva — o "em andamento" da Biblioteca."""
        with self._lock:
            return {linha["book_id"] for linha in self._con.execute("SELECT book_id FROM progresso")}

    def recomecar(self, book_id: str) -> None:
        """O botao "Recomecar do zero": esquece posicao, o que foi lido e os grifos.

        **Marcadores ficam** (estao inativos, ver a secao deles): sao anotacao,
        nao marca de progresso. Audio em cache tambem fica: e o mesmo livro, e o
        audio continua valendo.
        """
        with self._lock:
            for tabela in ("progresso", "capitulos_lidos", "concluidos", "ouvidas"):
                self._con.execute(f"DELETE FROM {tabela} WHERE book_id=?", (book_id,))  # noqa: S608 - nome fixo
            self._con.commit()

    # -- frases ouvidas (o grifo da tela Leitor) ---------------------------- #
    def marcar_ouvidas(self, book_id: str, de_ord: int, ate_ord: int) -> None:
        """Junta `[de_ord, ate_ord]` aos intervalos ja ouvidos do livro.

        Funde com quem encosta (`ate + 1 == de`) ou cruza: o vigia manda um
        pedaco a cada frase que termina, e cada pedaco comeca onde o anterior
        acabou — sem fundir, seria uma linha por frase.
        """
        de, ate = sorted((int(de_ord), int(ate_ord)))
        with self._lock:
            vizinhos = self._con.execute(
                "SELECT de_ord, ate_ord FROM ouvidas WHERE book_id=? AND de_ord<=? AND ate_ord>=?",
                (book_id, ate + 1, de - 1),
            ).fetchall()
            for linha in vizinhos:
                de, ate = min(de, linha["de_ord"]), max(ate, linha["ate_ord"])
            self._con.executemany(
                "DELETE FROM ouvidas WHERE book_id=? AND de_ord=?",
                [(book_id, linha["de_ord"]) for linha in vizinhos],
            )
            self._con.execute(
                "INSERT INTO ouvidas(book_id,de_ord,ate_ord) VALUES(?,?,?)", (book_id, de, ate)
            )
            self._con.commit()

    def ouvidas(self, book_id: str) -> list[tuple[int, int]]:
        """Os intervalos `[de, ate]` de `ord` ja ouvidos, em ordem."""
        with self._lock:
            linhas = self._con.execute(
                "SELECT de_ord, ate_ord FROM ouvidas WHERE book_id=? ORDER BY de_ord", (book_id,)
            ).fetchall()
        return [(int(linha["de_ord"]), int(linha["ate_ord"])) for linha in linhas]

    # -- marcadores -------------------------------------------------------- #
    # INATIVOS desde 2026-10-25: o botao "Marcar aqui" saiu da tela porque
    # nenhuma tela listava o que ele gravava. A tabela e estes metodos ficam
    # ate decidirem completar o recurso (lista + ir ate) ou apagar tudo.
    def adicionar_marcador(self, book_id: str, frase_ord: int, nota: str = "") -> int:
        with self._lock:
            cur = self._con.execute(
                "INSERT INTO marcadores(book_id,frase_ord,nota,criado_em) VALUES(?,?,?,?)",
                (book_id, frase_ord, nota, time.time()),
            )
            self._con.commit()
            return int(cur.lastrowid or 0)

    def marcadores(self, book_id: str) -> list[Marcador]:
        with self._lock:
            linhas = self._con.execute(
                "SELECT * FROM marcadores WHERE book_id=? ORDER BY frase_ord", (book_id,)
            ).fetchall()
        return [
            Marcador(
                id=linha["id"],
                book_id=linha["book_id"],
                frase_ord=linha["frase_ord"],
                nota=linha["nota"],
                criado_em=linha["criado_em"],
            )
            for linha in linhas
        ]

    def remover_marcador(self, id_: int) -> bool:
        with self._lock:
            cur = self._con.execute("DELETE FROM marcadores WHERE id=?", (id_,))
            self._con.commit()
            return bool(cur.rowcount)


def _prefixo_like(prefixo: str) -> str:
    """Prefixo de caminho seguro pro LIKE (`_` e `%` sao coringa no SQL)."""
    escapado = prefixo.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return escapado + "%"


def _para_livro(linha: sqlite3.Row | None) -> Livro | None:
    return Livro(**{campo: linha[campo] for campo in _CAMPOS}) if linha else None


def _para_progresso(linha: sqlite3.Row | None) -> Progresso | None:
    return Progresso(**{campo: linha[campo] for campo in _CAMPOS_PROGRESSO}) if linha else None
