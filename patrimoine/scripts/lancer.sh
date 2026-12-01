#!/usr/bin/env bash
# Ouvre Patrimoine dans le navigateur, en le (re)démarrant si besoin.
# C'est la commande de l'icône « Patrimoine » du lanceur (créée par install_chromebook.sh).
set -euo pipefail
umask 077          # journaux et fichiers créés lisibles par toi seul
cd "$(dirname "$0")/.."
URL="http://localhost:8502"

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

VERSION=$(git log -1 --format=%h -- src pyproject.toml scripts 2>/dev/null || true)

running() {
  if [ -n "$VERSION" ]; then
    curl -fsS "$URL/api/health" 2>/dev/null | grep -q "\"version\":\"$VERSION\""
  else
    curl -fsS "$URL/api/health" 2>/dev/null | grep -q '"ok":true'
  fi
}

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
if [ -f "$APPS/patrimoine.desktop" ]; then
  write_desktop "$PWD"              # ancien raccourci : remplacé par celui du nouveau logo
fi

if ! running; then
  mkdir -p logs
  # Une ancienne version tourne peut-être encore : on l'arrête, on attend que le port se libère,
  # puis on met les dépendances à jour.
  pkill -f "patrimoine dashboard" 2>/dev/null || true
  for _ in $(seq 10); do
    curl -fsS -o /dev/null "$URL" 2>/dev/null || break
    sleep 1
  done
  install_deps >> logs/app.log 2>&1 || true
  setsid nohup .venv/bin/patrimoine dashboard --no-browser >> logs/app.log 2>&1 < /dev/null &
  for _ in $(seq 60); do
    running && break
    sleep 1
  done
fi
xdg-open "$URL" >/dev/null 2>&1 || echo "Ouvrir $URL dans le navigateur."
