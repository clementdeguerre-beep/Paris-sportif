#!/usr/bin/env bash
# Installation ou mise à jour sur Chromebook (environnement Linux), Debian ou Ubuntu :
#   bash <(curl -fsSL https://raw.githubusercontent.com/clementdeguerre-beep/Paris-sportif/EMPREINTE/patrimoine/scripts/install_chromebook.sh) EMPREINTE
# EMPREINTE : les 40 caractères du commit à installer, donnés avec chaque mise à jour (deux fois dans la commande).
# Installe exactement ce commit (vérifié par git) dans ~/Patrimoine, dossier séparé : l'installation de Tennis Value
# dans ~/Paris-sportif n'est pas touchée. Ajoute l'icône « Patrimoine » au lanceur, puis ouvre l'application.
# Les données restent dans ~/.local/share/patrimoine, jamais dans le dossier du code.
#
# Tout le script est dans la fonction main, appelée à la toute dernière ligne : un téléchargement coupé n'exécute
# rien. Coupé juste après « main », ou lancé sans empreinte complète, il refuse : rien n'est installé.
set -euo pipefail

main() {
  local repo=clementdeguerre-beep/Paris-sportif
  local branch=claude/magical-cray-hh3qpu
  local dest="${DEST:-$HOME/Patrimoine}"
  local want=${1:-}

  if ! [[ $want =~ ^[0-9a-f]{40}$ ]]; then
    echo "Empreinte du commit absente ou incomplète (40 caractères, chiffres et lettres a à f) : rien n'a été" >&2
    echo "installé. Copie la commande complète donnée avec la mise à jour, empreinte comprise." >&2
    return 2
  fi
  command -v apt-get >/dev/null || { echo "Ce script demande Debian ou Ubuntu (apt)." >&2; return 1; }

  echo "== 1/4 Paquets système"
  sudo apt-get update -qq
  sudo apt-get install -y -qq git python3-venv curl

  echo "== 2/4 Code dans $dest (commit ${want:0:12})"
  if [ -d "$dest/.git" ]; then
    git -C "$dest" fetch -q origin "$branch"
  else
    # clone partiel, rien d'extrait avant la vérification du commit ; seul le dossier patrimoine/ le sera
    git clone -q --filter=blob:none --no-checkout --sparse -b "$branch" "https://github.com/$repo" "$dest"
    git -C "$dest" sparse-checkout set patrimoine
  fi
  # le commit demandé doit être sur la branche de Patrimoine (pas un commit d'une copie du dépôt)
  if ! git -C "$dest" merge-base --is-ancestor "$want" "origin/$branch" 2>/dev/null; then
    echo "Le commit ${want:0:12} n'est pas sur la branche de Patrimoine : rien n'a été changé." >&2
    return 1
  fi
  git -C "$dest" -c advice.detachedHead=false checkout -q --detach "$want"
  if [ "$(git -C "$dest" rev-parse HEAD)" != "$want" ]; then
    echo "Le code installé n'est pas le commit demandé : arrêt." >&2
    return 1
  fi
  cd "$dest/patrimoine"
  source scripts/commun.sh       # install_deps, raccourci du lanceur (fichier du commit vérifié)

  echo "== 3/4 Environnement Python (une à deux minutes)"
  python3 -m venv .venv
  .venv/bin/pip install -q --upgrade pip
  install_deps || return 1

  echo "== 4/4 Icône Patrimoine dans le lanceur"
  chmod +x scripts/lancer.sh
  local old
  old=$(old_shortcuts)
  write_shortcut
  if [ -n "$old" ]; then
    echo "Nouvelle icône. Si l'ancienne est encore épinglée à l'étagère, retire-la (clic droit) :"
    echo "elle n'ouvre plus rien. Épingle la nouvelle depuis le lanceur (dossier Applications Linux)."
  fi

  echo
  echo "Terminé : Patrimoine ${want:0:12} est installé."
  echo "Pour l'ouvrir : icône « Patrimoine » dans le lanceur (dossier Applications Linux)."
  echo "Tes données seront enregistrées dans ~/.local/share/patrimoine."
  "$dest/patrimoine/scripts/lancer.sh"
}

main "$@"
