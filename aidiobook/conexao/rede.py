"""Quem pode falar com o PC: so a rede da casa.

Duas perguntas, e as duas tem que dar sim:

1. O CELULAR tem endereco de rede local? (`ip_local`)
2. A placa do PC por onde o pedido CHEGOU esta numa rede que o Windows marca
   como Privada? (`RedesDaCasa`)

A segunda existe porque endereco privado nao quer dizer "casa": o Wi-Fi do
cafe e do hotel tambem da 192.168.x.x (auditoria de 2026-12-05). Quem sabe se
a rede e a de casa e o Windows — e o que ele pergunta quando o notebook entra
numa rede nova ("permitir que este PC seja descoberto?").

A lista de faixas e explicita, e nao `ipaddress.is_private`: o `is_private` da stdlib
inclui loopback, faixas de documentacao e de benchmark, e muda entre versoes do
Python. Aqui a pergunta e uma so — "este endereco e de uma rede local de
verdade?" — e a resposta tem que ser a mesma em todo Python.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger(__name__)

# RFC 1918 (IPv4 de rede local) e RFC 4193 (IPv6 de rede local). Link-local
# (169.254/16, fe80::/10) fica de fora: e o endereco que sobra quando o DHCP
# falhou, nao a rede onde o celular dele mora.
REDES_LOCAIS = tuple(
    ipaddress.ip_network(r) for r in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
)


def _desembrulhar(endereco: str | None) -> str:
    """`::ffff:192.168.0.5` -> `192.168.0.5`; sem zona (`%3`); lixo fica igual."""
    texto = (endereco or "").split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(texto)
    except ValueError:
        return texto
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return str(ip.ipv4_mapped)
    return str(ip)


def ip_local(endereco: str | None) -> bool:
    """O endereco e de uma rede privada? Lixo, vazio ou loopback -> `False`.

    IPv4 embrulhado em IPv6 (`::ffff:192.168.0.5`, que e como um socket
    dual-stack reporta um cliente IPv4) e desembrulhado antes de conferir.
    """
    try:
        ip = ipaddress.ip_address((endereco or "").split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return any(ip in rede for rede in REDES_LOCAIS)


def enderecos_do_pc() -> list[str]:
    """Os IPs locais deste PC, pra ir no QR. So IPv4 privado de placa ligada.

    Pode haver mais de um (cabo e Wi-Fi, ou uma placa virtual de VM). Vao
    todos: o celular tenta um por um, e o certificado garante que qualquer um
    que responda e este PC.
    """
    import socket

    import psutil

    try:
        placas = psutil.net_if_addrs()
        ligadas = {nome for nome, st in psutil.net_if_stats().items() if st.isup}
    except (OSError, psutil.Error) as exc:
        log.warning("nao consegui listar as placas de rede: %s", exc)
        return []
    saida: list[str] = []
    for nome, enderecos in placas.items():
        if nome not in ligadas:
            continue
        for e in enderecos:
            if e.family == socket.AF_INET and ip_local(e.address) and e.address not in saida:
                saida.append(e.address)
    return saida


# --------------------------------------------------------------------------- #
#  A rede e Privada, segundo o Windows?
# --------------------------------------------------------------------------- #
# Placas cujo perfil NAO e Publico (Privado ou Dominio) -> os IPv4 delas. So
# leitura, sem administrador. E o mesmo dado da tela "Propriedades da rede".
_CONSULTA = (
    "Get-NetConnectionProfile | Where-Object NetworkCategory -ne 'Public' | "
    "ForEach-Object { Get-NetIPAddress -InterfaceIndex $_.InterfaceIndex "
    "-AddressFamily IPv4 -ErrorAction SilentlyContinue | ForEach-Object IPAddress }"
)
INTERVALO_S = 30.0


def perguntar_ao_windows() -> set[str] | None:
    """Os IPs deste PC em rede Privada. `None` = nao deu pra perguntar.

    PowerShell pelo caminho completo do sistema (nunca pelo PATH, que outro
    programa poderia sombrear) e sem janela. Leva ~2 s, por isso roda na
    thread da `RedesDaCasa`, nunca num pedido.
    """
    exe = (
        Path(os.environ.get("SYSTEMROOT", r"C:\Windows"))
        / "System32"
        / "WindowsPowerShell"
        / "v1.0"
        / "powershell.exe"
    )
    if not exe.is_file():
        return None
    try:
        r = subprocess.run(  # noqa: S603 - comando fixo, sem nada vindo de fora
            [str(exe), "-NoProfile", "-NonInteractive", "-Command", _CONSULTA],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("nao consegui perguntar ao Windows qual rede e Privada: %s", exc)
        return None
    if r.returncode != 0:
        log.warning("o Windows nao respondeu qual rede e Privada (codigo %d)", r.returncode)
        return None
    return {linha.strip() for linha in r.stdout.splitlines() if ip_local(linha.strip())}


class RedesDaCasa:
    """Os IPs deste PC que estao em rede Privada, atualizados em segundo plano.

    Na duvida, NAO: antes da primeira resposta, ou se o Windows nao responder,
    a lista fica vazia e todo pedido e recusado. O notebook que sai de casa pro
    cafe com o app aberto deixa de aceitar em ate `INTERVALO_S`.
    """

    def __init__(
        self,
        consulta: Callable[[], set[str] | None] = perguntar_ao_windows,
        *,
        intervalo: float = INTERVALO_S,
    ) -> None:
        self._consulta = consulta
        self._intervalo = intervalo
        self._lock = threading.Lock()
        self._ips: frozenset[str] = frozenset()
        self._respondeu: bool | None = None  # None = ainda nao perguntou
        self._parar = threading.Event()
        self._thread: threading.Thread | None = None

    def atualizar(self) -> frozenset[str]:
        resposta = self._consulta()
        with self._lock:
            self._respondeu = resposta is not None
            novos = frozenset(_desembrulhar(ip) for ip in (resposta or ()))
            if novos != self._ips:
                log.info("redes privadas deste PC: %s", ", ".join(sorted(novos)) or "nenhuma")
            self._ips = novos
            return self._ips

    def iniciar(self) -> None:
        """Primeira pergunta ja na thread: abrir o app nao espera o Windows."""
        if self._thread is not None:
            return
        self._parar.clear()
        self._thread = threading.Thread(target=self._rodar, name="redes-da-casa", daemon=True)
        self._thread.start()

    def _rodar(self) -> None:
        while not self._parar.is_set():
            try:
                self.atualizar()
            except Exception:  # noqa: BLE001 - a thread nao pode morrer calada
                log.exception("falha ao conferir as redes privadas")
            self._parar.wait(self._intervalo)

    def parar(self) -> None:
        self._parar.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None

    def confia(self, ip_do_pc: str | None) -> bool:
        """O pedido chegou por uma placa em rede Privada?"""
        with self._lock:
            return _desembrulhar(ip_do_pc) in self._ips

    @property
    def ips(self) -> frozenset[str]:
        with self._lock:
            return self._ips

    @property
    def respondeu(self) -> bool | None:
        with self._lock:
            return self._respondeu
