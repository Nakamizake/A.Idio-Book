"""Quem e celular dele: codigo de uso unico, token por aparelho, revogacao.

O fluxo:

1. Ele clica "Conectar um celular" no PC. Nasce um CODIGO aleatorio (128 bits)
   que so existe na tela do PC, dentro do QR, e vale `VALIDADE_CODIGO_S`.
2. O celular le o QR e manda o codigo. Certo: ganha um TOKEN proprio (256
   bits) e o codigo morre — uso unico. Errado `MAX_TENTATIVAS` vezes: AQUELE
   endereco fica de fora ate o proximo QR. O codigo continua valendo pro
   celular dele — matar o codigo deixaria qualquer aparelho da rede impedir o
   pareamento so mandando lixo (auditoria de 2026-12-05). Quem protege contra
   chute sao os 128 bits, nao a contagem.
3. Dali em diante o celular so usa o token. O PC guarda o SHA-256 dele, nunca
   o token: quem copiar o arquivo de dispositivos nao consegue se passar por
   celular nenhum.

"Lembrar" e escolha dele, dos dois lados. Aparelho nao lembrado vive so na
memoria e some quando o app fecha — e o pareamento "so desta vez".
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import threading
import time
import unicodedata
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

log = logging.getLogger(__name__)

VALIDADE_CODIGO_S = 180
MAX_TENTATIVAS = 5
MAX_NOME = 40
MAX_ORIGENS = 1024  # enderecos lembrados por QR; teto de memoria
ARQUIVO = "dispositivos.json"


@dataclass
class Dispositivo:
    id: str
    nome: str
    hash_token: str
    criado_em: float
    visto_em: float
    lembrar: bool

    def publico(self) -> dict:
        """O que a tela pode mostrar. Sem o hash: ninguem precisa dele fora daqui."""
        return {
            "id": self.id,
            "nome": self.nome,
            "criado_em": self.criado_em,
            "visto_em": self.visto_em,
            "lembrar": self.lembrar,
        }


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def limpar_nome(nome: object) -> str:
    """Nome de aparelho vem da rede: so texto imprimivel, curto, sem quebra."""
    texto = "".join(
        c for c in str(nome or "") if not unicodedata.category(c).startswith("C")
    ).strip()
    return texto[:MAX_NOME] or "Celular"


class Pareamento:
    """Thread-safe: o servidor da rede chama de varias threads ao mesmo tempo."""

    def __init__(
        self, pasta: Path | None = None, *, relogio: Callable[[], float] = time.time
    ) -> None:
        self._arquivo = pasta / ARQUIVO if pasta is not None else None
        self._relogio = relogio
        self._lock = threading.RLock()
        self._dispositivos: dict[str, Dispositivo] = {}  # por hash do token
        self._codigo = ""
        self._codigo_expira = 0.0
        self._erros: dict[str, int] = {}  # por endereco de quem chutou
        self._carregar()

    # -- codigo de pareamento ----------------------------------------------- #
    def novo_codigo(self) -> tuple[str, float]:
        """Um codigo novo, que invalida o anterior. Devolve (codigo, expira_em)."""
        with self._lock:
            self._codigo = secrets.token_urlsafe(16)
            self._codigo_expira = self._relogio() + VALIDADE_CODIGO_S
            self._erros = {}
            return self._codigo, self._codigo_expira

    def cancelar_codigo(self) -> None:
        with self._lock:
            self._codigo, self._codigo_expira = "", 0.0
            self._erros = {}

    @property
    def aguardando(self) -> bool:
        with self._lock:
            return bool(self._codigo) and self._relogio() < self._codigo_expira

    def parear(
        self, codigo: object, nome: object, *, lembrar: bool, origem: str = ""
    ) -> tuple[Dispositivo, str] | None:
        """Codigo certo e dentro do prazo -> (dispositivo, token). Senao `None`.

        `origem` e o IP de quem pede. Errou `MAX_TENTATIVAS` vezes, esse IP
        nao tenta mais com este codigo — nem com o certo.
        O token so sai daqui UMA vez, nesta resposta. Perdeu, pareia de novo.
        """
        with self._lock:
            if not self.aguardando:
                return None
            if self._erros.get(origem, 0) >= MAX_TENTATIVAS:
                return None
            if not secrets.compare_digest(str(codigo or ""), self._codigo):
                if origem in self._erros or len(self._erros) < MAX_ORIGENS:
                    self._erros[origem] = self._erros.get(origem, 0) + 1
                    if self._erros[origem] == MAX_TENTATIVAS:
                        log.warning(
                            "pareamento: %s errou o codigo %d vezes — bloqueado ate o proximo QR",
                            origem or "?",
                            MAX_TENTATIVAS,
                        )
                return None
            self.cancelar_codigo()  # uso unico
            token = secrets.token_urlsafe(32)
            agora = self._relogio()
            disp = Dispositivo(
                id=secrets.token_hex(8),
                nome=limpar_nome(nome),
                hash_token=_hash(token),
                criado_em=agora,
                visto_em=agora,
                lembrar=bool(lembrar),
            )
            self._dispositivos[disp.hash_token] = disp
            self._salvar()
            log.info(
                "celular pareado: %s (%s)",
                disp.nome,
                "lembrado" if disp.lembrar else "so desta vez",
            )
            return disp, token

    # -- depois de pareado -------------------------------------------------- #
    def autenticar(self, token: object) -> Dispositivo | None:
        if not token or not isinstance(token, str):
            return None
        with self._lock:
            disp = self._dispositivos.get(_hash(token))
            if disp is not None:
                disp.visto_em = self._relogio()
            return disp

    def listar(self) -> list[dict]:
        with self._lock:
            return sorted(
                (d.publico() for d in self._dispositivos.values()), key=lambda d: d["criado_em"]
            )

    def por_id(self, id_: str) -> Dispositivo | None:
        with self._lock:
            return next((d for d in self._dispositivos.values() if d.id == id_), None)

    def revogar(self, id_: str) -> bool:
        with self._lock:
            alvo = next((h for h, d in self._dispositivos.items() if d.id == id_), None)
            if alvo is None:
                return False
            disp = self._dispositivos.pop(alvo)
            self._salvar()
            log.info("celular removido: %s", disp.nome)
            return True

    def fechar(self) -> None:
        """Grava o `visto_em` dos lembrados (ele muda a cada pedido, sem gravar)."""
        with self._lock:
            self._salvar()

    # -- disco -------------------------------------------------------------- #
    def _carregar(self) -> None:
        if self._arquivo is None or not self._arquivo.is_file():
            return
        try:
            itens = json.loads(self._arquivo.read_text(encoding="utf-8")).get("dispositivos", [])
            for item in itens:
                d = Dispositivo(**{k: item[k] for k in Dispositivo.__dataclass_fields__})
                if d.lembrar and len(d.hash_token) == 64:
                    self._dispositivos[d.hash_token] = d
        except (OSError, ValueError, KeyError, TypeError) as exc:
            # Arquivo estragado = nenhum celular lembrado. Pior caso: parear de
            # novo. Nunca derrubar o app por causa disto.
            log.warning("lista de celulares ilegivel (%s) — comecando vazia", exc)

    def _salvar(self) -> None:
        if self._arquivo is None:
            return
        lembrados = [asdict(d) for d in self._dispositivos.values() if d.lembrar]
        dados = json.dumps({"dispositivos": lembrados}, ensure_ascii=False, indent=1).encode(
            "utf-8"
        )
        try:
            self._arquivo.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._arquivo.with_suffix(".tmp")
            tmp.write_bytes(dados)
            tmp.replace(self._arquivo)
        except OSError as exc:
            log.warning("nao consegui gravar a lista de celulares: %s", exc)
