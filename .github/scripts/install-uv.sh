#!/usr/bin/env bash

##############################################################################
# Install the pinned uv release (linux x86_64) into a directory that holds
# nothing but uv and uvx. The release tarball is downloaded over HTTPS, its
# SHA-256 is compared with the digest pinned in .github/ci-tools/uv-pins.env
# BEFORE anything from it is extracted or run, and the installed binary must
# then report exactly the pinned version. No remote installer script is used.
#
# Usage: install-uv.sh --dest-dir <dir> [--pins <file>]
##############################################################################

set -o nounset
set -o errexit
set -E
set -o pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
pins="${script_dir}/../ci-tools/uv-pins.env"
dest=""

die() {
  echo "install-uv: ERROR: $*" >&2
  exit 1
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dest-dir) dest="${2:-}"; shift 2 ;;
    --pins) pins="${2:-}"; shift 2 ;;
    *) die "unknown argument: $1" ;;
  esac
done
[[ -n "$dest" ]] || die "--dest-dir is required"
[[ -f "$pins" ]] || die "pins file not found: ${pins}"
[[ "$(uname -s)-$(uname -m)" == "Linux-x86_64" ]] || die "only linux x86_64 is pinned, this is $(uname -s)-$(uname -m)"

# The pins file is parsed as data: exactly one line per key, strict value syntax.
pin() {
  local n
  n="$(grep -c "^$1=" "$pins" || true)"
  [[ "$n" == "1" ]] || die "$1 must be set exactly once in ${pins}"
  sed -n "s/^$1=//p" "$pins"
}
version="$(pin UV_VERSION)"
expected="$(pin UV_X86_64_LINUX_GNU_SHA256)"
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "malformed UV_VERSION in ${pins}"
[[ "$expected" =~ ^[0-9a-f]{64}$ ]] || die "malformed UV_X86_64_LINUX_GNU_SHA256 in ${pins} (64 lowercase hex digits)"

# The destination holds only uv and uvx, as regular files; it ends up on PATH.
mkdir -p -- "$dest"
[[ ! -L "$dest" && -d "$dest" ]] || die "destination is a symlink or not a directory: ${dest}"
for f in uv uvx; do
  [[ ! -L "${dest}/${f}" ]] || die "refusing to replace a symlink: ${dest}/${f}"
  [[ ! -e "${dest}/${f}" || -f "${dest}/${f}" ]] || die "not a regular file: ${dest}/${f}"
done
other="$(find "$dest" -mindepth 1 -maxdepth 1 ! -name uv ! -name uvx -print | head -n 1)"
[[ -z "$other" ]] || die "unexpected entry in ${dest}: ${other##*/}"

# Work in a temporary directory inside the destination so the final mv is an atomic rename.
tmp="$(mktemp -d "${dest}/.install-uv.XXXXXX")"
trap 'rm -rf -- "$tmp"' EXIT

asset="uv-x86_64-unknown-linux-gnu.tar.gz"
# -q first: curl then ignores any ~/.curlrc.
curl -q --fail --silent --show-error --location \
  --proto '=https' --proto-redir '=https' --tlsv1.2 \
  --retry 3 --connect-timeout 20 --max-time 300 \
  --output "${tmp}/${asset}" -- "https://github.com/astral-sh/uv/releases/download/${version}/${asset}"

actual="$(sha256sum "${tmp}/${asset}" | awk '{print $1}')"
[[ "$actual" == "$expected" ]] || die "SHA-256 mismatch for ${asset}: expected ${expected}, got ${actual}"

# Verified: extract exactly the two expected members, flattened.
mkdir "${tmp}/x"
tar -xzf "${tmp}/${asset}" -C "${tmp}/x" --strip-components=1 \
  "uv-x86_64-unknown-linux-gnu/uv" "uv-x86_64-unknown-linux-gnu/uvx"
for f in uv uvx; do
  [[ -f "${tmp}/x/${f}" && ! -L "${tmp}/x/${f}" ]] || die "${f} in the archive is not a regular file"
  chmod 0755 "${tmp}/x/${f}"
  mv -f -- "${tmp}/x/${f}" "${dest}/${f}"
done

reported="$("${dest}/uv" --version)"
echo "install-uv: ${reported}"
[[ "${reported%% (*}" == "uv ${version}" ]] || die "expected uv ${version}, got: ${reported}"
