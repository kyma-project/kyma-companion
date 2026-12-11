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
# The virtualenv is created from scratch ("venv --clear") and the directories that end up on PATH
# (--link-dir) must hold nothing unexpected; see the checks below.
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

# The virtualenv is always built from scratch. Its own site-packages is processed at every start of
# its interpreter (also with -I), so a stale or planted "*.pth" file in a pre-existing directory
# would run on every call below. "venv --clear" removes the old contents first, so it is only used
# on an empty directory or on something that is a virtualenv (has pyvenv.cfg), never on arbitrary
# data. Running the script twice in one job (install-poetry and setup-poetry both do) is fine: the
# second run replaces the first venv and recreates the "poetry" link.
if [[ -L "$venv_dir" ]]; then
  die "refusing to use a symlink as the virtualenv directory: ${venv_dir}"
fi
if [[ -e "$venv_dir" ]]; then
  [[ -d "$venv_dir" ]] || die "virtualenv path exists and is not a directory: ${venv_dir}"
  existing="$(ls -A "$venv_dir")" || die "cannot list ${venv_dir}"
  if [[ -n "$existing" && ! -f "${venv_dir}/pyvenv.cfg" ]]; then
    die "refusing to replace ${venv_dir}: it is not empty and not a virtualenv"
  fi
fi
# Likewise the link directory is put on PATH: it may only hold the poetry symlink.
if [[ -n "$link_dir" && -e "$link_dir" ]]; then
  [[ ! -L "$link_dir" && -d "$link_dir" ]] || die "link directory is a symlink or not a directory: ${link_dir}"
  other="$(find "$link_dir" -mindepth 1 -maxdepth 1 ! -name poetry -print | head -n 1)" || die "cannot list ${link_dir}"
  [[ -z "$other" ]] || die "unexpected entry in ${link_dir}: ${other##*/} (only a poetry symlink is allowed there)"
  if [[ -e "${link_dir}/poetry" && ! -L "${link_dir}/poetry" ]]; then
    die "${link_dir}/poetry exists and is not a symlink"
  fi
fi

clean_dir="$(mktemp -d)"
trap 'rm -rf -- "$clean_dir"' EXIT
cd -- "$clean_dir"

python3 -I -m venv --clear "$venv_dir"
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
  rm -f -- "${link_dir}/poetry"
  ln -s -- "${venv_dir}/bin/poetry" "${link_dir}/poetry"
  # The link must resolve and run through the venv interpreter.
  linked="$("${link_dir}/poetry" --version)"
  [[ "$linked" == "$reported" ]] || die "poetry via ${link_dir} reports '${linked}', expected '${reported}'"
fi
