"""Outils communs aux bancs d'attaque offensifs.

Tout se passe en LOCAL, sur des instances jetables lancées ici, avec des données fictives et une fausse adresse
d'API bancaire injoignable (aucun service tiers, aucune donnée réelle). Les chemins sont déduits de l'emplacement
du dépôt : rien n'est codé en dur, ces bancs tournent depuis n'importe quelle copie du dépôt.
"""
from __future__ import annotations

import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import time

import httpx

OFFENSIF = pathlib.Path(__file__).resolve().parent
PATRIMOINE = OFFENSIF.parents[1]                 # tests/offensif -> tests -> patrimoine
SRC = PATRIMOINE / "src"

# Permet aux bancs en « boîte blanche » d'importer patrimoine même sans installation éditable (pip install -e).
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

# Port de départ ; chaque banc prend un port distinct pour pouvoir tourner en parallèle.
PORT_BASE = int(os.environ.get("OFFENSIF_PORT_BASE", "8540"))
# Fausse API bancaire injoignable par défaut (aucune sortie vers un vrai service).
EB_API = os.environ.get("PATRIMOINE_EB_API", "http://127.0.0.1:9")
PIN = "482915"
WRONG = "590271"


def travail(nom: str = "") -> pathlib.Path:
    """Dossier de travail jetable (données de test), hors du dépôt. OFFENSIF_TMP permet d'en choisir un autre."""
    base = pathlib.Path(os.environ.get("OFFENSIF_TMP") or tempfile.gettempdir()) / "patrimoine-offensif"
    d = base / nom if nom else base
    d.mkdir(parents=True, exist_ok=True)
    return d


def cmd(*args: str) -> list[str]:
    """La ligne de commande de Patrimoine, via l'interpréteur courant (pas de chemin de venv codé en dur)."""
    return [sys.executable, "-m", "patrimoine.cli", *args]


def mode_file() -> pathlib.Path:
    """Fichier qui dit à la fausse banque quel comportement jouer (« xss » ou « montants »)."""
    return pathlib.Path(os.environ.get("OFFENSIF_FAKE_MODE_FILE") or (travail() / "fake-mode"))


def base_env(data: pathlib.Path, extra: dict | None = None) -> dict:
    env = dict(os.environ, PATRIMOINE_HOME=str(data), PATRIMOINE_NO_AUTOSYNC="1", PATRIMOINE_EB_API=EB_API,
               PYTHONPATH=str(SRC) + os.pathsep + os.environ.get("PYTHONPATH", ""))
    env.update(extra or {})
    return env


def wait_health(port: int, proc: subprocess.Popen | None = None, tries: int = 120) -> None:
    for _ in range(tries):
        try:
            if httpx.get(f"http://localhost:{port}/api/health", timeout=2).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        if proc is not None and proc.poll() is not None:
            break
        time.sleep(0.25)
    raise SystemExit(f"l'instance de test (port {port}) n'a pas démarré")


def start_server(port: int, data: pathlib.Path, extra_env: dict | None = None,
                 log: pathlib.Path | None = None) -> subprocess.Popen:
    out = open(log, "a") if log else subprocess.DEVNULL
    p = subprocess.Popen(cmd("dashboard", "--port", str(port), "--no-browser"), env=base_env(data, extra_env),
                         stdout=out, stderr=out, stdin=subprocess.DEVNULL, start_new_session=True)
    wait_health(port, p)
    return p


def stop(proc: subprocess.Popen | None) -> None:
    """Arrêt propre, comme Ctrl+C : l'application enregistre (chiffré) puis ferme les données."""
    if proc and proc.poll() is None:
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            proc.kill()
