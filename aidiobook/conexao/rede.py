"""Quem pode falar com o PC: so a rede da casa.

A lista e explicita, e nao `ipaddress.is_private`: o `is_private` da stdlib
inclui loopback, faixas de documentacao e de benchmark, e muda entre versoes do
Python. Aqui a pergunta e uma so — "este endereco e de uma rede local de
verdade?" — e a resposta tem que ser a mesma em todo Python.
"""

from __future__ import annotations

import ipaddress
import logging

log = logging.getLogger(__name__)

# RFC 1918 (IPv4 de rede local) e RFC 4193 (IPv6 de rede local). Link-local
# (169.254/16, fe80::/10) fica de fora: e o endereco que sobra quando o DHCP
# falhou, nao a rede onde o celular dele mora.
REDES_LOCAIS = tuple(
    ipaddress.ip_network(r) for r in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
)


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
