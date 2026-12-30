#!/usr/bin/env bash
# Update a Git checkout without rewriting local changes or pruning other images.
set -euo pipefail
cd "$(dirname "$0")/.."
if (( $# )); then
  echo "Usage: bash deploy/update.sh" >&2
  exit 2
fi
git pull --ff-only
docker compose up -d --build --wait
docker compose ps
