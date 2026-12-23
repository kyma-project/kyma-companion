#!/usr/bin/env bash

##############################################################################
# Download a file over HTTPS and verify its SHA-256 digest BEFORE it is made
# available at the destination path. The downloaded content is never executed
# by this script. On any failure nothing is left at the destination.
#
# Usage:
#   download-verified.sh --url <https-url> --sha256 <64-hex-digest> --output <path> [--mode <chmod-mode>]
#
# Exit codes:
#   0  downloaded and verified
#   2  usage error, missing/malformed expected digest, or an unusable --output (missing parent
#      directory, a symlink, or an existing non-regular file); nothing is downloaded
#   3  download failed
#   4  digest mismatch
#   5  no SHA-256 tool available
#
# Only HTTPS is ever used (curl --proto =https --proto-redir =https): there is deliberately no
# way to widen it by environment variable. The tests under .github/scripts/tests put a stub
# curl first on PATH instead.
##############################################################################

set -o nounset
set -o errexit
set -E
set -o pipefail

url=""
expected=""
output=""
mode="0755"

die() {
  local code="$1"
  shift
  echo "download-verified: ERROR: $*" >&2
  exit "$code"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --url) url="${2:-}"; shift 2 ;;
    --sha256) expected="${2:-}"; shift 2 ;;
    --output) output="${2:-}"; shift 2 ;;
    --mode) mode="${2:-}"; shift 2 ;;
    *) die 2 "unknown argument: $1" ;;
  esac
done

[[ -n "$url" ]] || die 2 "--url is required"
[[ -n "$output" ]] || die 2 "--output is required"
if [[ ! "$expected" =~ ^[0-9a-fA-F]{64}$ ]]; then
  die 2 "missing or malformed expected SHA-256 digest for ${url} (refusing to download)"
fi
expected="$(printf '%s' "$expected" | tr 'A-F' 'a-f')"

if command -v sha256sum >/dev/null 2>&1; then
  hash_cmd=(sha256sum)
elif command -v shasum >/dev/null 2>&1; then
  hash_cmd=(shasum -a 256)
else
  die 5 "neither sha256sum nor shasum is available"
fi

# The destination must be a new or existing REGULAR file in an existing directory: "mv -f" onto a
# directory (or a symlink to one) would put the payload inside it or outside the target path.
out_dir="$(dirname -- "$output")"
[[ -d "$out_dir" ]] || die 2 "output directory does not exist: ${out_dir}"
if [[ -L "$output" ]]; then
  die 2 "refusing to write to a symlink: ${output}"
fi
if [[ -e "$output" && ! -f "$output" ]]; then
  die 2 "output exists and is not a regular file: ${output}"
fi
tmp_dir="$(mktemp -d "${out_dir}/.download-verified.XXXXXX")"
cleanup() { rm -rf -- "$tmp_dir"; }
trap cleanup EXIT

payload="${tmp_dir}/payload"
# -q must be the first argument: it makes curl ignore any ~/.curlrc on the runner.
if ! curl -q --fail --silent --show-error --location \
  --proto "=https" --proto-redir "=https" --tlsv1.2 \
  --retry 3 --retry-connrefused --connect-timeout 20 --max-time 300 \
  --output "$payload" -- "$url"; then
  die 3 "download failed: ${url}"
fi

actual="$("${hash_cmd[@]}" "$payload" | awk '{print $1}')"
if [[ "$actual" != "$expected" ]]; then
  die 4 "SHA-256 mismatch for ${url}: expected ${expected}, got ${actual}"
fi

chmod "$mode" "$payload"
mv -f -- "$payload" "$output"
echo "download-verified: OK ${url} -> ${output} (sha256 ${actual})"
