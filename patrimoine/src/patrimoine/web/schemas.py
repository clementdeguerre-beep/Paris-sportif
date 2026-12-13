"""Base des corps de requête JSON.

Un champ inconnu est refusé (422) au lieu d'être ignoré en silence : un client qui envoie « id », « epoch » ou
« balance_cents » en plus voit sa requête rejetée, et une faute de frappe dans l'interface se voit tout de suite
au lieu de passer pour une valeur par défaut.
"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")
