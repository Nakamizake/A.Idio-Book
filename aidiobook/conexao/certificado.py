"""O certificado TLS do PC, e a impressao digital que vai no QR.

Autoassinado de proposito. Uma autoridade certificadora so serve pra provar que
um NOME pertence a alguem, e aqui nao ha nome: ha "este PC, que voce esta vendo
na sua frente". O QR leva a impressao SHA-256 do certificado, e o celular
recusa qualquer outro — e o mesmo arranjo de um pareamento Bluetooth, so que
com TLS de verdade por baixo.

Gerado uma vez e guardado. Trocar o certificado troca a impressao, e todo
celular pareado passa a recusar o PC ate parear de novo; por isso ele so e
refeito se sumir ou estiver ilegivel.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

ARQ_CHAVE = "pc-chave.pem"
ARQ_CERT = "pc-certificado.pem"
VALIDADE_DIAS = 3650


@dataclass(frozen=True)
class Certificado:
    chave: Path
    cert: Path
    impressao: str  # SHA-256 do DER, hex minusculo, sem separador


def impressao_de(cert_pem: bytes) -> str:
    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import Encoding

    der = x509.load_pem_x509_certificate(cert_pem).public_bytes(Encoding.DER)
    return hashlib.sha256(der).hexdigest()


def garantir(pasta: Path) -> Certificado:
    """Devolve o certificado do PC, criando na primeira vez."""
    chave, cert = pasta / ARQ_CHAVE, pasta / ARQ_CERT
    try:
        if chave.is_file() and cert.is_file():
            return Certificado(chave, cert, impressao_de(cert.read_bytes()))
    except (OSError, ValueError) as exc:
        # Arquivo corrompido: refazer e o unico caminho, e os celulares vao ter
        # que parear de novo. Fica no log, que e onde se procura o porque.
        log.warning("certificado do PC ilegivel (%s) — gerando outro", exc)
    return _gerar(pasta, chave, cert)


def _gerar(pasta: Path, chave: Path, cert: Path) -> Certificado:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    pasta.mkdir(parents=True, exist_ok=True)
    privada = ec.generate_private_key(ec.SECP256R1())
    nome = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "A.Idio Book")])
    agora = dt.datetime.now(dt.UTC)
    certificado = (
        x509.CertificateBuilder()
        .subject_name(nome)
        .issuer_name(nome)
        .public_key(privada.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(agora - dt.timedelta(days=1))
        .not_valid_after(agora + dt.timedelta(days=VALIDADE_DIAS))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(privada, hashes.SHA256())
    )
    # Os bytes inteiros antes de abrir qualquer arquivo (licao 105a): um erro
    # no meio nao pode deixar uma chave pela metade no disco.
    pem_chave = privada.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    pem_cert = certificado.public_bytes(serialization.Encoding.PEM)
    for destino, dados in ((chave, pem_chave), (cert, pem_cert)):
        tmp = destino.with_suffix(".tmp")
        tmp.write_bytes(dados)
        tmp.replace(destino)
    impressao = impressao_de(pem_cert)
    log.info("certificado do PC gerado; impressao %s", impressao)
    return Certificado(chave, cert, impressao)
