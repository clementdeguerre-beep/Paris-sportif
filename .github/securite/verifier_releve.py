"""Vérifie un relevé de cotes avant qu'il entre dans le dépôt (workflow fetch-odds.yml, tâche « Enregistrement »).

Le relevé est produit par une autre tâche, qui exécute le code de tennis-value et ses dépendances sans droit
d'écriture. Cette tâche-ci peut écrire dans le dépôt : elle n'accepte donc que de NOUVEAUX relevés CSV compressés
au format attendu (data/snapshots/AAAA-MM/AAAAMMJJTHHMMSSZ.csv.gz, voir tennisvalue/ingest/snapshots.py), jamais
un autre fichier (du code, un lien, un fichier existant à remplacer). Bibliothèque standard seulement.

Usage : python3 verifier_releve.py <dossier du relevé téléchargé> <tennis-value/data/snapshots>
Copie les relevés valides dans le second dossier ; s'arrête (code 1) au premier fichier refusé, sans rien copier.
"""
from __future__ import annotations

import csv
import gzip
import io
import os
import re
import stat
import sys
from pathlib import Path

HEADER = ["fetched_at", "event_id", "sport_key", "commence_time", "player_1", "player_2", "book",
          "book_update", "odds_1", "odds_2"]
MONTH = re.compile(r"\d{4}-(0[1-9]|1[0-2])")
NAME = re.compile(r"(\d{4})(\d{2})\d{2}T\d{6}Z\.csv\.gz")
MAX_FILES = 20
MAX_GZ = 5 * 1024 * 1024            # un relevé fait quelques dizaines de Kio
MAX_CSV = 50 * 1024 * 1024
MAX_ROWS = 200_000


class Refus(Exception):
    pass


def _check_csv(data: bytes, rel: str) -> None:
    if not data.startswith(b"\x1f\x8b"):
        raise Refus(f"{rel} : pas un fichier gzip")
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as gz:
            raw = gz.read(MAX_CSV + 1)
    except (OSError, EOFError) as e:
        raise Refus(f"{rel} : gzip illisible ({e})") from None
    if len(raw) > MAX_CSV:
        raise Refus(f"{rel} : plus de {MAX_CSV} octets une fois décompressé")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise Refus(f"{rel} : contenu qui n'est pas du texte UTF-8") from None
    rows = csv.reader(io.StringIO(text, newline=""))
    if next(rows, None) != HEADER:
        raise Refus(f"{rel} : en-tête inattendu (colonnes de odds_snapshots attendues)")
    for n, row in enumerate(rows, start=2):
        if n > MAX_ROWS:
            raise Refus(f"{rel} : plus de {MAX_ROWS} lignes")
        if len(row) != len(HEADER):
            raise Refus(f"{rel} : ligne {n} avec {len(row)} colonnes au lieu de {len(HEADER)}")


def collect(src: Path, dest: Path) -> list[tuple[str, bytes]]:
    """Liste (chemin relatif, contenu) des relevés de src, ou Refus au premier écart."""
    found: list[tuple[str, bytes]] = []
    for entry in sorted(os.scandir(src), key=lambda e: e.name):
        st = os.lstat(entry.path)
        if not stat.S_ISDIR(st.st_mode) or not MONTH.fullmatch(entry.name):
            raise Refus(f"{entry.name} : seuls des dossiers AAAA-MM sont admis à la racine du relevé")
        for f in sorted(os.scandir(entry.path), key=lambda e: e.name):
            rel = f"{entry.name}/{f.name}"
            fst = os.lstat(f.path)
            if not stat.S_ISREG(fst.st_mode):
                raise Refus(f"{rel} : pas un fichier ordinaire (lien, dossier ou fichier spécial)")
            m = NAME.fullmatch(f.name)
            if not m or f"{m[1]}-{m[2]}" != entry.name:
                raise Refus(f"{rel} : nom inattendu (AAAAMMJJTHHMMSSZ.csv.gz, dans le dossier de son mois)")
            if fst.st_size > MAX_GZ:
                raise Refus(f"{rel} : plus de {MAX_GZ} octets")
            if os.path.lexists(dest / entry.name / f.name):
                raise Refus(f"{rel} : ce relevé existe déjà dans le dépôt (jamais réécrit)")
            fd = os.open(f.path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as fh:
                data = fh.read(MAX_GZ + 1)
            if len(data) > MAX_GZ:
                raise Refus(f"{rel} : plus de {MAX_GZ} octets")
            _check_csv(data, rel)
            found.append((rel, data))
            if len(found) > MAX_FILES:
                raise Refus(f"plus de {MAX_FILES} relevés d'un coup")
    if not found:
        raise Refus("aucun relevé dans l'artefact")
    return found


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    src, dest = Path(argv[1]), Path(argv[2])
    try:
        if not dest.is_dir() or dest.is_symlink():
            raise Refus(f"{dest} : dossier des relevés introuvable")
        files = collect(src, dest)
    except Refus as e:
        print(f"Relevé refusé, rien n'est enregistré : {e}", file=sys.stderr)
        return 1
    for rel, data in files:
        month = dest / rel.split("/")[0]
        if month.is_symlink():
            print(f"Relevé refusé, rien n'est enregistré : {month} est un lien", file=sys.stderr)
            return 1
        month.mkdir(exist_ok=True)
        with open(dest / rel, "xb") as fh:          # "x" : jamais d'écrasement
            fh.write(data)
        print(rel)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
