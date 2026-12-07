#!/usr/bin/env bash
# Regenerate the CI-only constraints files. uv only.
# Not uv.lock (Streamlit Cloud ranks it above requirements.txt) and not
# requirements.txt: these files live under ci/ where Streamlit Cloud ignores them.
set -euo pipefail
cd "$(dirname "$0")/.."

uv pip compile pyproject.toml --group dev --python-version 3.12 --no-header \
  --custom-compile-command "ci/refresh-constraints.sh" \
  -o ci/constraints-package.txt

# App env = requirements.txt + pytest, on 3.11 (scikit-learn 1.2.2 has no wheels past it).
# The input file sits in the repo root so "-r requirements.txt" resolves.
printf -- '-r requirements.txt\npytest\n' > .app-constraints.in
trap 'rm -f .app-constraints.in' EXIT
uv pip compile .app-constraints.in --python-version 3.11 --no-header \
  --custom-compile-command "ci/refresh-constraints.sh" \
  -o ci/constraints-app.txt
