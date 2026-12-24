#!/usr/bin/env bash
# Start git2url on http://localhost:8000. The first run installs it.
set -euo pipefail
cd "$(dirname "$0")/.."

[[ -x .venv/bin/pip ]] || python3 -m venv --clear .venv
.venv/bin/pip install --quiet --editable .

mkdir -p data
if [[ ! -f data/token ]]; then
  (umask 077 && python3 -c 'import secrets; print(secrets.token_urlsafe(24))' >data/token)
fi
GIT2URL_TOKEN=$(cat data/token) exec .venv/bin/python -m git2url
