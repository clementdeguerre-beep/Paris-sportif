"""Emplacement des données et réglages de lancement.

Les données personnelles vivent HORS du dépôt git, dans ~/.local/share/patrimoine
(ou $XDG_DATA_HOME/patrimoine, ou $PATRIMOINE_HOME). Un `git pull`, un `git add -A`
ou une réinstallation ne peuvent donc ni les effacer ni les publier.
"""
from __future__ import annotations

import os
from pathlib import Path

HOST = "127.0.0.1"   # l'application n'écoute que sur l'ordinateur
PORT = 8502          # Tennis Value utilise 8501


def data_dir() -> Path:
    if os.environ.get("PATRIMOINE_HOME"):
        return Path(os.environ["PATRIMOINE_HOME"]).expanduser()
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base).expanduser() / "patrimoine"


def db_path() -> Path:
    return data_dir() / "patrimoine.sqlite"
