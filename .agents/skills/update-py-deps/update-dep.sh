#!/usr/bin/env bash
# Usage: update-dep.sh <subproject_dir> <pkg_spec> [extra_uv_add_args...]
# pkg_spec: package name, optionally with a PEP 508 version specifier, passed to "uv add" as is
# (e.g. "mypy" for the latest release, or "mypy>=1.2,<2" as the conflict fallback; quote the latter).
# A bare name resolves to the latest release, written as ">=X.Y.Z,<NEXT_MAJOR" (--bounds major).
# Extra args (e.g. --group test) are passed through to uv add.
set -euo pipefail

SUBPROJECT_DIR="$1"
PKG_SPEC="$2"
shift 2
EXTRA_ARGS=("$@")

# Extract the bare package name (no extras, no version specifier) for the uv.lock lookup
PKG="$(printf '%s' "$PKG_SPEC" | sed 's/[][<>=!~ @;].*$//')"
# uv.lock stores normalised names: lowercase, runs of "-", "_" and "." become "-".
PKG_LOCK="$(printf '%s' "$PKG" | tr '[:upper:]' '[:lower:]' | sed 's/[-_.][-_.]*/-/g')"

cd "$SUBPROJECT_DIR"

# Prints the locked version of a package (first entry of uv.lock with that name), or nothing.
locked_version() {
  awk -v pkg="$1" '
    /^\[\[package\]\]/ { name = "" }
    /^name = / { name = $3; gsub(/"/, "", name) }
    /^version = / && name == pkg { v = $3; gsub(/"/, "", v); print v; exit }
  ' uv.lock
}

OLD="$(locked_version "$PKG_LOCK")"
# "uv add" re-resolves with the existing uv.lock as a preference and keeps the locked version while it still
# satisfies the requirement, so ask for an upgrade of the target package explicitly (it is also needed when
# PKG_SPEC is a bare name, which the --bounds major default then writes as ">=X.Y.Z,<NEXT_MAJOR").
uv add --upgrade-package "$PKG" --bounds major "$PKG_SPEC" "${EXTRA_ARGS[@]+"${EXTRA_ARGS[@]}"}"
NEW="$(locked_version "$PKG_LOCK")"
uv run poe pre-commit-check
git add -A
git commit -m "deps: update ${PKG} from v${OLD} to v${NEW}"
