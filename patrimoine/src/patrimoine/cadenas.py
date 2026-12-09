"""Cadenas : connexion chiffrée https://localhost:8502, facultative (Réglages → Connexion sécurisée).

Chrome n'affiche le cadenas qu'avec un certificat signé par une autorité qu'il reconnaît. Aucune autorité publique
ne signe « localhost » : Patrimoine crée donc la sienne, que tu importes une fois dans le Chromebook.
- Elle est limitée par une contrainte de noms à localhost, 127.0.0.0/8 et ::1 : Chrome refuse tout certificat
  qu'elle aurait signé pour un autre site (contrainte appliquée aux autorités importées à la main).
- Sa clé privée ne sert qu'une fois, à signer le certificat du serveur, puis elle est oubliée : jamais écrite sur
  le disque. Personne ne peut plus rien signer avec cette autorité, même en volant tous les fichiers.
Le certificat du serveur et sa clé restent dans le dossier des données (lisibles par toi seul), hors du coffre : le
serveur en a besoin avant le déverrouillage, pour afficher l'écran du code PIN. Les voler ne permettrait que de se
faire passer pour https://localhost sur cet ordinateur, ce que permet déjà un programme qui y tourne.

Le serveur continue d'accepter http://localhost:8502 sur le même port (web/aiguillage.py) : l'adresse de retour de
la banque, les favoris et le lanceur marchent comme avant ; la page passe en https d'elle-même quand le navigateur
reconnaît le certificat (sinon elle reste en http : rien ne se bloque).
"""
from __future__ import annotations

import datetime as dt
import ipaddress
import logging
import ssl
import threading
from pathlib import Path

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from patrimoine import coffre, config

log = logging.getLogger("patrimoine")

VALIDITY_DAYS = 3650                                   # dix ans ; ensuite, nouveau certificat à importer
NAMES = ("localhost",)
NETWORKS = (ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("::1/128"))
ADDRESSES = (ipaddress.ip_address("127.0.0.1"), ipaddress.ip_address("::1"))
FILENAME = "Patrimoine-certificat.crt"               # nom proposé au téléchargement

_lock = threading.Lock()
_context: ssl.SSLContext | None = None
_loaded = False


def folder() -> Path:
    return config.data_dir() / "https"


def authority_path() -> Path:
    return folder() / "autorite.crt"


def cert_path() -> Path:
    return folder() / "serveur.crt"


def key_path() -> Path:
    return folder() / "serveur.key"


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _name(common: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Patrimoine"),
                      x509.NameAttribute(NameOID.COMMON_NAME, common)])


def create() -> dict:
    """Crée une autorité à usage unique et le certificat du serveur qu'elle signe (remplace ceux d'avant)."""
    now = _now()
    start, end = now - dt.timedelta(days=1), now + dt.timedelta(days=VALIDITY_DAYS)

    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = _name(f"Patrimoine – localhost ({now:%d/%m/%Y %Hh%M})")       # 64 caractères au plus
    ca_ski = x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key())
    authority = (
        x509.CertificateBuilder()
        .subject_name(ca_name).issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(start).not_valid_after(end)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.KeyUsage(digital_signature=False, content_commitment=False, key_encipherment=False,
                                     data_encipherment=False, key_agreement=False, key_cert_sign=True,
                                     crl_sign=True, encipher_only=False, decipher_only=False), critical=True)
        .add_extension(x509.NameConstraints(
            permitted_subtrees=[x509.DNSName(n) for n in NAMES] + [x509.IPAddress(n) for n in NETWORKS],
            excluded_subtrees=None), critical=True)
        .add_extension(ca_ski, critical=False)
        .sign(ca_key, hashes.SHA256())
    )

    server_key = ec.generate_private_key(ec.SECP256R1())
    server = (
        x509.CertificateBuilder()
        .subject_name(_name("localhost")).issuer_name(ca_name)
        .public_key(server_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(start).not_valid_after(end)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(n) for n in NAMES]
                                                   + [x509.IPAddress(a) for a in ADDRESSES]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False,
                                     data_encipherment=False, key_agreement=False, key_cert_sign=False,
                                     crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(server_key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ca_ski), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    del ca_key                                          # oubliée : seule sa signature du certificat du serveur reste

    pem = serialization.Encoding.PEM
    coffre._prepare_dir()
    d = folder()
    d.mkdir(mode=0o700, exist_ok=True)
    d.chmod(0o700)
    with _lock:
        coffre._write(server_key.private_bytes(pem, serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()), key_path())
        coffre._write(server.public_bytes(pem) + authority.public_bytes(pem), cert_path())
        coffre._write(authority.public_bytes(pem), authority_path())
        _reset()
    log.info("connexion sécurisée : nouveau certificat")
    return state()


def remove() -> None:
    """Retire le certificat : le serveur ne parle plus que http (l'autorité importée ne sert alors plus à rien)."""
    with _lock:
        for p in (key_path(), cert_path(), authority_path()):
            p.unlink(missing_ok=True)
        try:
            folder().rmdir()
        except OSError:
            pass
        _reset()


def _reset() -> None:
    global _context, _loaded
    _context, _loaded = None, False


def _load() -> ssl.SSLContext | None:
    if not (cert_path().exists() and key_path().exists()):
        return None
    try:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(cert_path(), key_path())
        ctx.set_alpn_protocols(["http/1.1"])
        return ctx
    except (OSError, ssl.SSLError, ValueError):
        log.exception("connexion sécurisée : certificat illisible, le serveur reste en http")
        return None


def context() -> ssl.SSLContext | None:
    """Contexte TLS du serveur, ou None sans certificat (lu une fois, puis gardé en mémoire)."""
    global _context, _loaded
    with _lock:
        if not _loaded:
            _context, _loaded = _load(), True
        return _context


FOREIGN = ("Le certificat enregistré n'est pas celui que Patrimoine a créé : désactive puis réactive la connexion "
           "sécurisée (Réglages).")


def _check_authority(authority: x509.Certificate) -> None:
    """Autorité de Patrimoine : autorité sans intermédiaire possible, contrainte (critique) à localhost seulement."""
    try:
        basic = authority.extensions.get_extension_for_class(x509.BasicConstraints)
        names = authority.extensions.get_extension_for_class(x509.NameConstraints)
    except x509.ExtensionNotFound:
        raise ValueError(FOREIGN) from None
    expected = {x509.DNSName(n) for n in NAMES} | {x509.IPAddress(n) for n in NETWORKS}
    if not (basic.critical and basic.value.ca and basic.value.path_length == 0 and names.critical
            and not names.value.excluded_subtrees and set(names.value.permitted_subtrees or ()) == expected):
        raise ValueError(FOREIGN)


def authority_pem() -> bytes:
    """L'autorité à importer, vérifiée avant chaque envoi : c'est bien une autorité de Patrimoine (contrainte à
    localhost) et c'est elle qui a signé le certificat que le serveur présente. Un fichier remplacé par un autre
    programme (par exemple une autorité sans contrainte, qui permettrait d'usurper n'importe quel site une fois
    importée) est refusé."""
    pem = authority_path().read_bytes()
    try:
        authority = x509.load_pem_x509_certificate(pem)
        server = x509.load_pem_x509_certificate(cert_path().read_bytes())
    except ValueError:
        raise ValueError(FOREIGN) from None
    _check_authority(authority)
    try:
        server.verify_directly_issued_by(authority)
    except (ValueError, TypeError, InvalidSignature):
        raise ValueError(FOREIGN) from None
    return pem


def state() -> dict:
    """État affiché dans Réglages (rien de secret : l'autorité est un certificat public)."""
    if context() is None or not authority_path().exists():
        return {"active": False}
    try:
        authority = x509.load_pem_x509_certificate(authority_pem())
    except (OSError, ValueError):
        return {"active": False}
    end = authority.not_valid_after_utc
    common = authority.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    return {"active": True,
            "name": common[0].value if common else "Patrimoine",
            "fingerprint": ":".join(f"{b:02X}" for b in authority.fingerprint(hashes.SHA256())),
            "expires": end.date().isoformat(),
            "expired": end <= _now()}
