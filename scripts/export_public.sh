#!/usr/bin/env bash
# Export the tree at a given commit as a fresh, history-free repository and
# prove it clean with gitleaks. This is the publish step: the public copy is
# one commit, authored Vallarian <hello@example.com>, carrying no history.
#
# Usage:
#   scripts/export_public.sh <sha> [outdir]
#
#   <sha>     commit to export: full or abbreviated sha, branch or tag name
#   [outdir]  where to build the export (default: a fresh temp directory)
#
# The export is a plain directory with its own .git: check it, push it, or
# hand it over as the public copy. gitleaks runs over the exported history;
# a non-zero exit fails the script.
set -euo pipefail

SHA="${1:?usage: export_public.sh <sha> [outdir]}"
REPO_ROOT="$(git rev-parse --show-toplevel)"

# The commit must exist here.
git -C "$REPO_ROOT" rev-parse --verify --quiet "${SHA}^{commit}" >/dev/null \
  || { echo "export_public: no such commit: $SHA" >&2; exit 1; }

OUT="${2:-$(mktemp -d "${TMPDIR:-/tmp}/rcl-public-XXXXXX")}"
mkdir -p "$OUT"

# The tree at that commit, with no .git carried over.
git -C "$REPO_ROOT" archive "$SHA" | tar -x -C "$OUT"

# One commit, no history, authored for the public copy.
git -C "$OUT" init -q -b main
git -C "$OUT" add -A
GIT_AUTHOR_NAME="Vallarian" GIT_AUTHOR_EMAIL="hello@example.com" \
GIT_COMMITTER_NAME="Vallarian" GIT_COMMITTER_EMAIL="hello@example.com" \
  git -C "$OUT" commit -q -m "Initial public import"

# Prove it clean over its whole (single-commit) history.
gitleaks detect --source "$OUT" --redact --exit-code 1

COMMITS="$(git -C "$OUT" rev-list --count HEAD)"
echo "exported ${SHA} -> ${OUT}: ${COMMITS} commit(s), author Vallarian <hello@example.com>, gitleaks clean"
