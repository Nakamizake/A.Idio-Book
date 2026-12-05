"""Verificar atualizacoes (1.5.0): a UNICA conversa do app com a internet.

DESLIGADA por padrao (decisao dele, 2026-12-05). Desligada, nenhum byte sai
desta maquina — exatamente como ate a 1.4.0. Ligada, as regras sao estas, e
cada uma tem teste:

1. **Um pedido, sempre o mesmo.** `GET` em `HOST` + `CAMINHO`, constantes
   deste arquivo. Nada do usuario vai junto: sem cookie, sem identificador; o
   `User-Agent` leva so o nome do app e a versao (o GitHub recusa pedido sem
   `User-Agent`).
2. **Da resposta sai SO o numero da versao**, conferido por regex. A pagina
   que o botao abre e montada AQUI, com o numero validado — nenhuma URL vinda
   da rede e aberta, seguida ou mostrada.
3. **Nao baixa e nao roda nada.** Mostra "versao X disponivel"; o botao abre a
   pagina do release no navegador, e ele baixa e roda o instalador como sempre
   fez (o instalador atualiza por cima e preserva `dados\\`).
4. **Biblioteca padrao** (`http.client` + `ssl`, que no Windows usa o
   repositorio de certificados do proprio sistema). `httpx` e `certifi`
   continuam proibidos no pacote — `scripts/nada_de_rede.py` segue valendo.
5. **Quando:** uma vez a cada abertura do app (alguns segundos depois, pra nao
   competir com a janela abrindo) e quando ele clica "Verificar agora".

O teste `test_o_app_nao_tem_codigo_de_rede_de_saida` permite `http.client` em
UM arquivo do app: este. Codigo de rede em qualquer outro lugar derruba a suite.
"""

from __future__ import annotations

import http.client
import json
import logging
import re
import ssl
import threading
import time
import webbrowser
from collections.abc import Callable
from typing import TYPE_CHECKING

from aidiobook import __version__

if TYPE_CHECKING:
    from aidiobook.ui.runtime import Runtime

log = logging.getLogger(__name__)

HOST = "api.github.com"
CAMINHO = "/repos/Nakamizake/A.Idio-Book/releases/latest"
PAGINA = "https://github.com/Nakamizake/A.Idio-Book/releases"
TIMEOUT_S = 10
MAX_RESPOSTA = 512 * 1024  # a resposta real tem ~5 KB; o teto e contra lixo
ATRASO_S = 5.0
_VERSAO = re.compile(r"^v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})$")


class ErroDeConsulta(Exception):
    pass


def tupla(versao: str) -> tuple[int, int, int] | None:
    """`"v1.5.0"` -> `(1, 5, 0)`. Qualquer outra coisa -> `None`."""
    m = _VERSAO.match(str(versao or "").strip())
    return (int(m[1]), int(m[2]), int(m[3])) if m else None


def versao_da_resposta(dados: object) -> str:
    """O numero da versao do JSON do GitHub, validado. So isso sai dali."""
    if not isinstance(dados, dict):
        raise ErroDeConsulta("resposta inesperada do GitHub")
    t = tupla(str(dados.get("tag_name", "")))
    if t is None:
        raise ErroDeConsulta("o GitHub nao informou um numero de versao valido")
    return "{}.{}.{}".format(*t)


def consultar() -> str:
    """A versao mais nova publicada. Erro de rede vira `ErroDeConsulta`."""
    ctx = ssl.create_default_context()  # confere o certificado e o nome do host
    conexao = http.client.HTTPSConnection(HOST, timeout=TIMEOUT_S, context=ctx)
    try:
        conexao.request(
            "GET",
            CAMINHO,
            headers={
                "User-Agent": f"A.Idio-Book/{__version__}",
                "Accept": "application/vnd.github+json",
            },
        )
        resposta = conexao.getresponse()
        if resposta.status != 200:
            raise ErroDeConsulta(f"o GitHub respondeu {resposta.status}")
        corpo = resposta.read(MAX_RESPOSTA + 1)
        if len(corpo) > MAX_RESPOSTA:
            raise ErroDeConsulta("resposta grande demais")
        return versao_da_resposta(json.loads(corpo))
    except (OSError, http.client.HTTPException, ValueError) as exc:
        # OSError cobre sem internet, DNS, timeout e certificado recusado.
        raise ErroDeConsulta(f"nao consegui falar com o GitHub ({exc})") from exc
    finally:
        conexao.close()


def pagina_da_versao(versao: str) -> str:
    """URL montada aqui, nunca lida da rede (regra 2)."""
    t = tupla(versao)
    return f"{PAGINA}/tag/v{t[0]}.{t[1]}.{t[2]}" if t else PAGINA


class Atualizacao:
    """O que a secao "Atualizacoes" dos Ajustes mostra e faz."""

    def __init__(self, runtime: Runtime, consulta: Callable[[], str] = consultar) -> None:
        self._rt = runtime
        self._consulta = consulta
        self._lock = threading.Lock()
        self._verificando = False
        self._mais_nova = ""  # ultima versao que o GitHub informou
        self._erro = ""
        self._quando: float | None = None
        self._avisada = ""  # pra o aviso de "versao nova" sair uma vez so

    @property
    def permitido(self) -> bool:
        return bool(self._rt.cfg.app.atualizacao.verificar)

    def _nova(self) -> str:
        """A versao publicada, SE for maior que esta. Senao vazio."""
        atual, nova = tupla(__version__), tupla(self._mais_nova)
        return self._mais_nova if atual and nova and nova > atual else ""

    def status(self) -> dict:
        with self._lock:
            return {
                "permitido": self.permitido,
                "atual": __version__,
                "nova": self._nova(),
                "verificando": self._verificando,
                "erro": self._erro,
                "quando": self._quando,
            }

    # -- ligar e desligar --------------------------------------------------- #
    def permitir(self, sim: bool) -> dict:
        from aidiobook.settings import gravar_config_usuario, load_config

        try:
            gravar_config_usuario("app.yaml", {"atualizacao": {"verificar": bool(sim)}})
            self._rt.cfg = load_config()
        except Exception as exc:  # noqa: BLE001 - disco cheio, permissao
            log.exception("nao consegui gravar a opcao de atualizacao")
            return {"ok": False, "erro": f"nao consegui salvar: {exc}"}
        if sim:
            self.verificar_em_fundo()
        else:
            with self._lock:
                self._mais_nova, self._erro, self._quando = "", "", None
        self._avisar()
        return {"ok": True, **self.status()}

    def iniciar_se_permitido(self) -> None:
        if self.permitido:
            self.verificar_em_fundo(atraso=ATRASO_S)

    # -- verificar ---------------------------------------------------------- #
    def verificar_em_fundo(self, *, atraso: float = 0.0) -> dict:
        with self._lock:
            ja_rodando, self._verificando = self._verificando, True
        if ja_rodando:
            return {"ok": True, **self.status()}
        threading.Thread(
            target=self._rodar, args=(atraso,), name="atualizacao", daemon=True
        ).start()
        self._avisar()
        return {"ok": True, **self.status()}

    def _rodar(self, atraso: float) -> None:
        if atraso:
            time.sleep(atraso)
        try:
            self.verificar()
        finally:
            with self._lock:
                self._verificando = False
            self._avisar()

    def verificar(self) -> dict:
        """Consulta agora (bloqueia ate `TIMEOUT_S`). So com a opcao ligada."""
        if not self.permitido:
            # Regra de ouro: desligado, nada sai — nem por clique direto na API.
            return {"ok": False, "erro": "a verificacao de atualizacoes esta desligada"}
        try:
            versao = self._consulta()
        except ErroDeConsulta as exc:
            with self._lock:
                self._erro, self._quando = str(exc), time.time()
            log.info("verificar atualizacao: %s", exc)
            return {"ok": False, "erro": str(exc)}
        with self._lock:
            self._mais_nova, self._erro, self._quando = versao, "", time.time()
            nova = self._nova()
            avisar = bool(nova) and nova != self._avisada
            if avisar:
                self._avisada = nova
        log.info("verificar atualizacao: publicada %s, instalada %s", versao, __version__)
        if avisar:
            self._rt.bus.publicar(
                "aviso", msg=f"Versão {nova} disponível. Veja em Ajustes > Atualizações."
            )
        return {"ok": True, **self.status()}

    def abrir_pagina(self) -> dict:
        """Abre o release no navegador. Quem baixa e ele, la."""
        with self._lock:
            url = pagina_da_versao(self._nova()) if self._nova() else PAGINA
        try:
            webbrowser.open(url)
        except Exception as exc:  # noqa: BLE001 - sem navegador padrao
            return {"ok": False, "erro": f"nao consegui abrir o navegador ({exc})", "url": url}
        return {"ok": True, "url": url}

    def _avisar(self) -> None:
        self._rt.bus.publicar("atualizacao", **self.status())
