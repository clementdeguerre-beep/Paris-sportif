#!/usr/bin/env bash
# Lance les bancs offensifs contre des instances LOCALES jetables de Patrimoine.
#
# Rien ne sort vers un service tiers : la « banque » est fake_eb.py (local), les données sont fictives et jetables,
# toutes les instances écoutent sur 127.0.0.1. Les chemins sont déduits du dépôt ; aucun chemin absolu codé en dur.
#
# Usage :
#   bash lancer.sh                 # tout (bancs HTTP, chiffrement, horloge, parcours navigateur)
#   bash lancer.sh banc1 verrou    # seulement les cibles nommées
# Cibles : banc1 banc2 banc3 banc4 banc5 horloge verrou https interface   (navig = verrou+https+interface)
#
# Variables : OFFENSIF_PY (python à utiliser), OFFENSIF_TMP (dossier de travail), OFFENSIF_PORT_BASE (port de départ).
set -u

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP="$(cd "$HERE/../.." && pwd)"                       # patrimoine/
export OFFENSIF_PY="${OFFENSIF_PY:-$(command -v python3 || command -v python)}"
export OFFENSIF_TMP="${OFFENSIF_TMP:-$(mktemp -d)}"
export OFFENSIF_PORT_BASE="${OFFENSIF_PORT_BASE:-8540}"
export PYTHONPATH="$APP/src${PYTHONPATH:+:$PYTHONPATH}"
PB="$OFFENSIF_PORT_BASE"
WORK="$OFFENSIF_TMP/patrimoine-offensif"
mkdir -p "$WORK"/{verrou-shots,https-shots,retour-shots,ui-shots,xss-shots}
export OFFENSIF_FAKE_MODE_FILE="$WORK/fake-mode"
FAKE_PORT=$((PB + 9))
export OFFENSIF_FAKE_REDIRECT="http://localhost:$((PB + 2))/api/banques/retour"

TARGETS=("$@"); [ ${#TARGETS[@]} -eq 0 ] && TARGETS=(banc1 banc2 banc3 banc4 banc5 horloge verrou https interface)
want() { for t in "${TARGETS[@]}"; do [ "$t" = "$1" ] && return 0; [ "$t" = "navig" ] && case "$1" in verrou|https|interface) return 0;; esac; done; return 1; }

rc=0
hr() { echo; echo "======================================================================"; echo "  $*"; echo "======================================================================"; }

start() {  # $1=port $2=datadir ; lit EB et TTL dans l'environnement
  local port="$1" data="$2"
  rm -rf "$data"
  ( cd "$APP"
    export PATRIMOINE_HOME="$data" PATRIMOINE_NO_AUTOSYNC=1 PATRIMOINE_EB_API="${EB:-http://127.0.0.1:9}"
    [ -n "${TTL:-}" ] && export PATRIMOINE_CONFIRM_TTL="$TTL"
    setsid nohup "$OFFENSIF_PY" -m patrimoine.cli dashboard --port "$port" --no-browser >>"$WORK/server-$port.log" 2>&1 </dev/null & )
  for _ in $(seq 120); do curl -fsS --noproxy '*' "http://localhost:$port/api/health" >/dev/null 2>&1 && return 0; sleep 0.5; done
  echo "ÉCHEC: l'instance de test (port $port) n'a pas démarré ; voir $WORK/server-$port.log"; return 1
}
stop() {  # $1=port  (crochet : pkill/pgrep ne se trouvent pas eux-mêmes)
  local p="patrimoine.cli dashboar[d] --port $1"
  pkill -f "$p" 2>/dev/null; for _ in $(seq 120); do pgrep -f "$p" >/dev/null || return 0; sleep 0.25; done; return 0
}
py() { "$OFFENSIF_PY" "$@"; }
node_run() { OFFENSIF_PORT="$1" node "$HERE/navigateur/$2" "${@:3}"; }

# ---------------------------------------------------------------- bancs HTTP (serveur lancé ici)
if want banc1; then hr "Banc 1 — API, verrou, injections (A1–A18)"
  # banc1 réinitialise puis relance le serveur en cours de route : il a besoin du dossier de données et du TTL
  TTL=2 start "$PB" "$WORK/banc1-data" &&
    { PATRIMOINE_HOME="$WORK/banc1-data" CONFIRM_TTL=2 ATTENTE_CONFIRMATION=3 \
        py "$HERE/banc1.py" "http://localhost:$PB" || rc=1; }; stop "$PB"; fi

if want banc2; then hr "Banc 2 — sonde d'un autre site, imports lourds (A19–A20)"
  start $((PB+1)) "$WORK/banc2-data" && { py "$HERE/banc2.py" "http://localhost:$((PB+1))" || rc=1; }; stop $((PB+1)); fi

if want banc3; then hr "Banc 3 — données tierces piégées, retour de banque (A21–A31)"
  P3=$((PB+2))
  py "$HERE/fake_eb.py" "$FAKE_PORT" >>"$WORK/fake-$FAKE_PORT.log" 2>&1 & FK=$!
  EB="http://127.0.0.1:$FAKE_PORT" TTL=3 start "$P3" "$WORK/banc3-data" && {
    OFFENSIF_BASE="http://localhost:$P3" py "$HERE/banc3.py" prep || rc=1
    node_run "$P3" xss.js    || rc=1
    node_run "$P3" retour.js || rc=1
    OFFENSIF_BASE="http://localhost:$P3" py "$HERE/banc3.py" attack || rc=1
  }
  stop "$P3"; kill "$FK" 2>/dev/null; fi

if want banc4; then hr "Banc 4 — chiffrement au repos (E1–E12, se lance tout seul)"
  py "$HERE/banc4.py" || rc=1; fi

if want banc5; then hr "Banc 5 — sauvegarde piégée, schémas, ReDoS, slowloris (G1–G8)"
  P5=$((PB+5))
  TTL=3 start "$P5" "$WORK/banc5-data" && {
    py "$HERE/banc5.py" "http://localhost:$P5" prep || rc=1
    node_run "$P5" xss_sauvegarde.js "http://localhost:$P5" || rc=1
    py "$HERE/banc5.py" "http://localhost:$P5" attack || rc=1
  }; stop "$P5"; fi

if want horloge; then hr "Banc horloge — verrou et temps (H1–H5, boîte blanche)"
  py "$HERE/horloge.py" || rc=1; fi

# ---------------------------------------------------------------- parcours navigateur (Chromium)
if want verrou; then hr "Navigateur — parcours complet du verrouillage (66 vérifications)"
  P=$((PB+6)); TTL=3 start "$P" "$WORK/verrou-data" && { node_run "$P" verrou.js || rc=1; }; stop "$P"; fi

if want https; then hr "Navigateur — cadenas https de bout en bout (21 vérifications)"
  P=$((PB+7)); start "$P" "$WORK/https-e2e-data" && { node_run "$P" https.js || rc=1; }; stop "$P"; fi

if want interface; then hr "Navigateur — confirmations dans l'interface (ui)"
  P=$((PB+8)); TTL=3 start "$P" "$WORK/ui-data" && { node_run "$P" interface.js || rc=1; }; stop "$P"; fi

hr "Terminé (code $rc). Journaux et captures : $WORK"
exit $rc
