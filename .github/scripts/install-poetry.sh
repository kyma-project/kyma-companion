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
#   install-poetry.sh --venv-dir <dir> [--requirements <file>] [--link-dir <dir>]
#
# --link-dir creates <dir>/poetry, a symlink to <venv-dir>/bin/poetry, and nothing else.
# The composite actions put ONLY that directory on PATH: the whole venv/bin must not be
# on PATH, or later steps would resolve python, pip, virtualenv, ... inside the Poetry
# virtualenv (a plain "pip install" would then install into it). The symlinked script
# still runs with the venv interpreter because its shebang is an absolute path.
#
# Python is always run isolated (-I) and from a fresh empty directory: composite
# action steps run in $GITHUB_WORKSPACE, which can hold a pull request checkout, and
# "python -m <module>" would otherwise import e.g. ./venv/__main__.py or ./pip/__main__.py
# from the checkout. Paths are made absolute before changing directory.
##############################################################################

set -o nounset
set -o errexit
set -E
set -o pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
requirements="${script_dir}/../ci-tools/poetry-requirements.txt"
venv_dir=""
link_dir=""

die() {
  echo "install-poetry: ERROR: $*" >&2
  exit 1
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --venv-dir) venv_dir="${2:-}"; shift 2 ;;
    --requirements) requirements="${2:-}"; shift 2 ;;
    --link-dir) link_dir="${2:-}"; shift 2 ;;
    *) die "unknown argument: $1" ;;
  esac
done

[[ -n "$venv_dir" ]] || die "--venv-dir is required"
# Absolute paths: the script changes to an empty directory below.
case "$venv_dir" in /*) ;; *) venv_dir="${PWD}/${venv_dir}" ;; esac
case "$requirements" in /*) ;; *) requirements="${PWD}/${requirements}" ;; esac
if [[ -n "$link_dir" ]]; then
  case "$link_dir" in /*) ;; *) link_dir="${PWD}/${link_dir}" ;; esac
fi
[[ -f "$requirements" ]] || die "requirements file not found: ${requirements}"
grep -q -- '--hash=sha256:' "$requirements" || die "no hashes found in ${requirements}"

expected="$(sed -n 's/^poetry==\([0-9][0-9.]*\).*/\1/p' "$requirements" | head -n 1)"
[[ -n "$expected" ]] || die "poetry is not pinned (poetry==X.Y.Z) in ${requirements}"

clean_dir="$(mktemp -d)"
trap 'rm -rf -- "$clean_dir"' EXIT
cd -- "$clean_dir"

python3 -I -m venv "$venv_dir"
"${venv_dir}/bin/python" -I -m pip install \
  --isolated --disable-pip-version-check --no-cache-dir \
  --require-hashes --only-binary=:all: \
  -r "$requirements"

# Safe to execute now: everything installed matched a committed hash.
reported="$("${venv_dir}/bin/poetry" --version)"
echo "install-poetry: ${reported}"
# Exact comparison of the version token ("Poetry (version X.Y.Z)"), not a substring match.
reported_version="$(printf '%s\n' "$reported" | sed -n 's/^Poetry (version \([^)]*\))$/\1/p')"
[[ "$reported_version" == "$expected" ]] || die "expected Poetry ${expected}, got: ${reported}"

if [[ -n "$link_dir" ]]; then
  mkdir -p -- "$link_dir"
  ln -sf -- "${venv_dir}/bin/poetry" "${link_dir}/poetry"
  # The link must resolve and run through the venv interpreter.
  linked="$("${link_dir}/poetry" --version)"
  [[ "$linked" == "$reported" ]] || die "poetry via ${link_dir} reports '${linked}', expected '${reported}'"
fi
