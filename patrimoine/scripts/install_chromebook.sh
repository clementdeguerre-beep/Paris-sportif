#!/usr/bin/env bash
# Installation sur Chromebook (environnement Linux) ou Debian/Ubuntu :
#   bash <(curl -fsSL https://raw.githubusercontent.com/clementdeguerre-beep/Paris-sportif/claude/magical-cray-hh3qpu/patrimoine/scripts/install_chromebook.sh)
# Installe Patrimoine dans ~/Patrimoine (dossier séparé : l'installation de Tennis Value dans
# ~/Paris-sportif n'est pas touchée), ajoute l'icône « Patrimoine » au lanceur, puis ouvre
# l'application. Relançable sans risque : sert aussi à mettre à jour.
# Les données restent dans ~/.local/share/patrimoine, jamais dans le dossier du code.
set -euo pipefail

REPO=clementdeguerre-beep/Paris-sportif
BRANCH=claude/magical-cray-hh3qpu
DEST="${DEST:-$HOME/Patrimoine}"

command -v apt-get >/dev/null || { echo "Ce script demande Debian ou Ubuntu (apt)."; exit 1; }

# Raccourci du lanceur ChromeOS. ChromeOS garde en mémoire l'icône d'un raccourci tant que son nom de fichier
# ne change pas : le raccourci porte donc le nom du logo, et l'ancien (patrimoine.desktop) est supprimé.
APPS="$HOME/.local/share/applications"
write_desktop() {      # $1 = dossier patrimoine/
  mkdir -p "$APPS"
  cat > "$APPS/patrimoine-cairn.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Patrimoine
Comment=Tableau de bord de finances personnelles : comptes, dépenses, budgets, placements
Exec=$1/scripts/lancer.sh
Icon=$1/src/patrimoine/web/static/logo-cairn.png
Terminal=false
Categories=Office;Finance;
DESKTOP
  rm -f "$APPS/patrimoine.desktop"
}

# Dépendances vérifiées par empreinte (requirements.lock) : une bibliothèque modifiée ou piégée est refusée.
# Si l'ordinateur n'a pas de paquet précompilé pour une version figée, installation classique en dernier recours ;
# jamais quand une empreinte ne correspond pas (signe d'un téléchargement altéré).
install_deps() {
  local out
  if out=$(.venv/bin/pip install -q --require-hashes -r requirements.lock 2>&1); then
    .venv/bin/pip install -q --no-deps -e . && return 0
  fi
  if grep -q "DO NOT MATCH THE HASHES" <<<"$out"; then
    echo "ALERTE : une dépendance téléchargée ne correspond pas à son empreinte. Rien n'a été installé." >&2
    return 1
  fi
  echo "Installation vérifiée impossible sur cet ordinateur ; installation classique." >&2
  .venv/bin/pip install -q -e .
}


echo "== 1/4 Paquets système"
sudo apt-get update -qq
sudo apt-get install -y -qq git python3-venv curl

echo "== 2/4 Code dans $DEST"
if [ -d "$DEST/.git" ]; then
  git -C "$DEST" pull -q --ff-only
else
  # clone partiel : seul le dossier patrimoine/ est téléchargé
  git clone -q --filter=blob:none --sparse -b "$BRANCH" "https://github.com/$REPO" "$DEST"
  git -C "$DEST" sparse-checkout set patrimoine
fi
cd "$DEST/patrimoine"

echo "== 3/4 Environnement Python (une à deux minutes)"
python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
install_deps || exit 1

echo "== 4/4 Icône Patrimoine dans le lanceur"
chmod +x scripts/lancer.sh
write_desktop "$DEST/patrimoine"

echo
echo "Terminé. Pour ouvrir l'application : icône « Patrimoine » dans le lanceur (dossier Applications Linux)."
echo "Tes données seront enregistrées dans ~/.local/share/patrimoine."
"$DEST/patrimoine/scripts/lancer.sh"
