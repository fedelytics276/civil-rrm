#!/usr/bin/env bash
# Regenerate packages/api-client from the FastAPI services and fail if the result differs from
# what is committed (design: "CI regenerates packages/api-client ... and fails the build if the
# generated client changes without a commit").
#
# Usage, from anywhere inside the repository:
#   scripts/check-api-client.sh            # regenerate and fail on drift (CI)
#   scripts/check-api-client.sh --write    # regenerate only, for committing the result locally
#
# Needs uv (Python services) and pnpm with installed workspace dependencies.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"

client="packages/api-client"
generated=("$client/openapi" "$client/src/generated")

if command -v uv >/dev/null 2>&1; then
  python=(uv run --frozen python)
elif [[ -x .venv/bin/python ]]; then
  python=(.venv/bin/python)
else
  echo "check-api-client: uv not found and no .venv; run 'uv sync' first" >&2
  exit 2
fi

# Remove stale documents first so a deleted service also shows up as drift.
rm -rf "$client/openapi"
"${python[@]}" scripts/openapi/export_openapi.py --out "$client/openapi" >/dev/null
node "$client/scripts/generate.mjs"

if [[ "${1:-}" == "--write" ]]; then
  exit 0
fi

# Drift = regenerated files that differ from the index (committed or staged) or are not tracked.
untracked="$(git ls-files --others --exclude-standard -- "${generated[@]}")"
if ! git diff --quiet -- "${generated[@]}" || [[ -n "$untracked" ]]; then
  echo "check-api-client: the generated API client is out of date with the services:" >&2
  git --no-pager diff --stat -- "${generated[@]}" >&2
  if [[ -n "$untracked" ]]; then
    echo "untracked:" >&2
    echo "$untracked" >&2
  fi
  echo "Run scripts/check-api-client.sh --write and commit the result." >&2
  exit 1
fi
echo "check-api-client: generated client matches the services"
