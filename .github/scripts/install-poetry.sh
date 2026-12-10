#!/usr/bin/env bash

##############################################################################
# Install Poetry into a dedicated virtualenv from the committed requirements
# file with hashes for Poetry and ALL of its transitive dependencies
# (.github/ci-tools/poetry-requirements.txt). pip refuses to install anything
# whose hash is not listed (--require-hashes) or that is not pinned, and
# --only-binary prevents running build scripts of source distributions.
# The install.python-poetry.org script is deliberately not used.
#
# Usage:
#   install-poetry.sh --venv-dir <dir> [--requirements <file>]
#
# Afterwards <venv-dir>/bin must be on PATH (the composite action does that).
##############################################################################

set -o nounset
set -o errexit
set -E
set -o pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
requirements="${script_dir}/../ci-tools/poetry-requirements.txt"
venv_dir=""
python_bin="${PYTHON:-python3}"

die() {
  echo "install-poetry: ERROR: $*" >&2
  exit 1
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --venv-dir) venv_dir="${2:-}"; shift 2 ;;
    --requirements) requirements="${2:-}"; shift 2 ;;
    *) die "unknown argument: $1" ;;
  esac
done

[[ -n "$venv_dir" ]] || die "--venv-dir is required"
[[ -f "$requirements" ]] || die "requirements file not found: ${requirements}"
grep -q -- '--hash=sha256:' "$requirements" || die "no hashes found in ${requirements}"

expected="$(sed -n 's/^poetry==\([0-9][0-9.]*\).*/\1/p' "$requirements" | head -n 1)"
[[ -n "$expected" ]] || die "poetry is not pinned (poetry==X.Y.Z) in ${requirements}"

"$python_bin" -m venv "$venv_dir"
"${venv_dir}/bin/python" -m pip install \
  --isolated --disable-pip-version-check --no-cache-dir \
  --require-hashes --only-binary=:all: \
  -r "$requirements"

# Safe to execute now: everything installed matched a committed hash.
reported="$("${venv_dir}/bin/poetry" --version)"
echo "install-poetry: ${reported}"
# Exact comparison of the version token ("Poetry (version X.Y.Z)"), not a substring match.
reported_version="$(printf '%s\n' "$reported" | sed -n 's/^Poetry (version \([^)]*\))$/\1/p')"
[[ "$reported_version" == "$expected" ]] || die "expected Poetry ${expected}, got: ${reported}"
