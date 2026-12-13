# Fonctions communes à install_chromebook.sh et lancer.sh.
# À charger avec « source scripts/commun.sh » depuis le dossier patrimoine/.

# --------------------------------------------------------------------------- dépendances
# Dépendances vérifiées par empreinte (requirements.lock) : une bibliothèque modifiée ou piégée est refusée.
# Si l'ordinateur n'a pas de paquet précompilé pour une version figée, installation classique en dernier recours ;
# jamais quand une empreinte ne correspond pas (signe d'un téléchargement altéré).
install_deps() {
  local out
  if out=$(.venv/bin/pip install -q --require-hashes -r requirements.lock 2>&1); then
    .venv/bin/pip install -q --no-deps -e . || return 1
    deps_signature > "$DEPS_STAMP"
    return 0
  fi
  if grep -q "DO NOT MATCH THE HASHES" <<<"$out"; then
    echo "ALERTE : une dépendance téléchargée ne correspond pas à son empreinte. Rien n'a été installé." >&2
    return 1
  fi
  echo "Installation vérifiée impossible sur cet ordinateur ; installation classique." >&2
  .venv/bin/pip install -q -e . || return 1
  deps_signature > "$DEPS_STAMP"
}

# Empreinte des fichiers qui décrivent les dépendances, notée après chaque installation réussie.
# Tant qu'elle ne change pas, lancer.sh ne relance pas pip : l'application démarre en quelques secondes.
DEPS_STAMP=.venv/.dependances-installees
deps_signature() { cat requirements.lock pyproject.toml | sha256sum | cut -c1-16; }
deps_up_to_date() { [ -f "$DEPS_STAMP" ] && [ "$(cat "$DEPS_STAMP")" = "$(deps_signature)" ]; }

# --------------------------------------------------------------------------- journal
# Journal borné : au-delà de 5 Mo (par défaut), il devient <fichier>.1 et l'ancien .1 est effacé.
rotate_log() {
  local file=$1 max=${2:-5000000}
  if [ -f "$file" ] && [ "$(wc -c < "$file")" -gt "$max" ]; then
    mv -f "$file" "$file.1"
  fi
}

# --------------------------------------------------------------------------- raccourci du lanceur
# ChromeOS garde en mémoire l'icône d'un raccourci tant que le nom de son fichier ne change pas. Ce nom contient
# donc l'empreinte de l'icône : une nouvelle icône donne un nouveau raccourci, et les anciens raccourcis
# Patrimoine sont supprimés. Une icône épinglée à l'étagère est alors à épingler de nouveau.
APPS="$HOME/.local/share/applications"
ICON_FILE=src/patrimoine/web/static/logo-rond.png

shortcut_path() { echo "$APPS/patrimoine-$(sha256sum "$ICON_FILE" | cut -c1-12).desktop"; }

old_shortcuts() {      # raccourcis Patrimoine (ils lancent scripts/lancer.sh) autres que celui de l'icône actuelle
  local target f
  target=$(shortcut_path) || return 0
  for f in "$APPS"/patrimoine*.desktop; do
    if [ "$f" != "$target" ] && grep -qs '^Exec=.*/scripts/lancer\.sh' "$f"; then
      printf '%s\n' "$f"
    fi
  done
}

write_shortcut() {     # crée le raccourci de l'icône actuelle, puis supprime les anciens
  local target old
  target=$(shortcut_path) || return 1
  mkdir -p "$APPS" || return 1
  cat > "$target.tmp" <<DESKTOP || return 1
[Desktop Entry]
Type=Application
Name=Patrimoine
Comment=Tableau de bord de finances personnelles : comptes, dépenses, budgets, placements
Exec=$PWD/scripts/lancer.sh
Icon=$PWD/$ICON_FILE
Terminal=false
Categories=Office;Finance;
DESKTOP
  mv -f "$target.tmp" "$target" || return 1
  old_shortcuts | while IFS= read -r old; do rm -f "$old"; done
}
