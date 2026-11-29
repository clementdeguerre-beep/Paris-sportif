#!/usr/bin/env bash
# Ouvre Patrimoine dans le navigateur, en le (re)démarrant si besoin.
# C'est la commande de l'icône « Patrimoine » du lanceur (créée par install_chromebook.sh).
set -euo pipefail
cd "$(dirname "$0")/.."
URL="http://localhost:8502"
VERSION=$(git log -1 --format=%h -- src pyproject.toml scripts 2>/dev/null || true)

running() {
  if [ -n "$VERSION" ]; then
    curl -fsS "$URL/api/health" 2>/dev/null | grep -q "\"version\":\"$VERSION\""
  else
    curl -fsS "$URL/api/health" 2>/dev/null | grep -q '"ok":true'
  fi
}

if ! running; then
  mkdir -p logs
  # Une ancienne version tourne peut-être encore : on l'arrête, on attend que le port se libère,
  # puis on met les dépendances à jour.
  pkill -f "patrimoine dashboard" 2>/dev/null || true
  for _ in $(seq 10); do
    curl -fsS -o /dev/null "$URL" 2>/dev/null || break
    sleep 1
  done
  .venv/bin/pip install -q -e . >> logs/app.log 2>&1 || true
  setsid nohup .venv/bin/patrimoine dashboard --no-browser >> logs/app.log 2>&1 < /dev/null &
  for _ in $(seq 60); do
    running && break
    sleep 1
  done
fi
xdg-open "$URL" >/dev/null 2>&1 || echo "Ouvrir $URL dans le navigateur."
