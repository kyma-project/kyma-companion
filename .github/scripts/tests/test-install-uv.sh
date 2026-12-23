#!/usr/bin/env bash

##############################################################################
# Offline tests for the REAL install-uv.sh (linux x86_64 only, like the script).
# A stub "curl" first on PATH serves a local fake release tarball, so nothing is
# downloaded. They guard against changes that silently drop verification:
#   - a digest mismatch installs nothing;
#   - malformed or duplicated pins stop the script before any download;
#   - symlinks and foreign files in the destination are refused;
#   - the version check is an exact comparison;
#   - curl is only ever called with HTTPS-only options.
#
# Usage: .github/scripts/tests/test-install-uv.sh
##############################################################################

# ok/fail never fail, so "A && ok || fail" is a safe if/else here.
# shellcheck disable=SC2015,SC2012
set -o nounset
set -o errexit
set -E
set -o pipefail

tests_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
install_uv="${tests_dir}/../install-uv.sh"

work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
failures=0

ok() { echo "  ok   $1"; }
fail() { echo "  FAIL $1"; failures=$((failures + 1)); }

# Fake release: uv and uvx are shell scripts printing $1 as their version line.
make_tarball() { # <version-line> <output>
  local d="${work}/pkg/uv-x86_64-unknown-linux-gnu"
  rm -rf "${work}/pkg"
  mkdir -p "$d"
  printf '#!/bin/sh\necho "%s"\n' "$1" >"${d}/uv"
  printf '#!/bin/sh\necho "uvx"\n' >"${d}/uvx"
  chmod +x "${d}/uv" "${d}/uvx"
  tar -czf "$2" -C "${work}/pkg" uv-x86_64-unknown-linux-gnu
}
make_pins() { # <version> <sha256> <output>
  printf 'UV_VERSION=%s\nUV_X86_64_LINUX_GNU_SHA256=%s\n' "$1" "$2" >"$3"
}

# Stub curl: records its arguments and copies $STUB_TARBALL to the --output file.
mkdir -p "${work}/stub"
cat >"${work}/stub/curl" <<'STUB'
#!/usr/bin/env bash
echo "$*" >>"${STUB_LOG}"
out=""
while [[ $# -gt 0 ]]; do
  if [[ "$1" == "--output" ]]; then out="$2"; fi
  shift
done
cp -- "${STUB_TARBALL}" "$out"
STUB
chmod +x "${work}/stub/curl"
export STUB_LOG="${work}/curl.log"
export STUB_TARBALL="${work}/uv.tar.gz"
export PATH="${work}/stub:${PATH}"

# run <dest> <pins> -> sets rc
run() {
  rc=0
  : >"$STUB_LOG"
  "$install_uv" --dest-dir "$1" --pins "$2" >"${work}/out.log" 2>&1 || rc=$?
}
expect_fail() { # <name>
  if [[ "$rc" -ne 0 ]]; then ok "$1 (exit ${rc})"; else fail "$1: expected a failure"; fi
}

make_tarball "uv 0.13.13 (abc123 2026-12-04 x86_64-unknown-linux-gnu)" "$STUB_TARBALL"
digest="$(sha256sum "$STUB_TARBALL" | awk '{print $1}')"
make_pins 0.13.13 "$digest" "${work}/pins-good.env"

echo "install-uv.sh (stub curl, no network):"

run "${work}/d1" "${work}/pins-good.env"
if [[ "$rc" -eq 0 ]]; then ok "positive control installs"; else fail "positive control"; cat "${work}/out.log"; fi
[[ "$(ls -A "${work}/d1" | tr '\n' ' ')" == "uv uvx " ]] && ok "destination holds only uv and uvx" || fail "destination content: $(ls -A "${work}/d1")"
[[ -x "${work}/d1/uv" && ! -L "${work}/d1/uv" ]] && ok "uv is an executable regular file" || fail "uv file type"
grep -q -- "--proto =https" "$STUB_LOG" && grep -q -- "--proto-redir =https" "$STUB_LOG" && grep -q -- "--tlsv1.2" "$STUB_LOG" \
  && grep -q -- "^-q " "$STUB_LOG" && grep -q -- "https://github.com/astral-sh/uv/releases/download/0.13.13/uv-x86_64-unknown-linux-gnu.tar.gz" "$STUB_LOG" \
  && ok "curl called with -q, HTTPS-only options and the pinned release URL" || fail "curl arguments: $(cat "$STUB_LOG")"
run "${work}/d1" "${work}/pins-good.env"
[[ "$rc" -eq 0 ]] && ok "second run into the same destination works" || fail "second run"

# Digest mismatch: nothing installed, no leftovers.
flipped="${digest%?}$([[ "${digest: -1}" == "0" ]] && echo 1 || echo 0)"
make_pins 0.13.13 "$flipped" "${work}/pins-flip.env"
run "${work}/d2" "${work}/pins-flip.env"
expect_fail "digest mismatch is refused"
grep -q "SHA-256 mismatch" "${work}/out.log" && ok "failure names the mismatch" || fail "mismatch message"
[[ -z "$(ls -A "${work}/d2")" ]] && ok "nothing installed or left behind after a mismatch" || fail "d2 content: $(ls -A "${work}/d2")"

# Malformed pins stop before any download.
bad_pins() { # <name> <file-content>
  printf '%b' "$2" >"${work}/pins-bad.env"
  run "${work}/d3" "${work}/pins-bad.env"
  expect_fail "$1"
  [[ ! -s "$STUB_LOG" ]] && ok "  no download attempted" || fail "  curl was called for: $1"
}
bad_pins "short digest" "UV_VERSION=0.13.13\nUV_X86_64_LINUX_GNU_SHA256=abc\n"
bad_pins "uppercase digest" "UV_VERSION=0.13.13\nUV_X86_64_LINUX_GNU_SHA256=${digest^^}\n"
bad_pins "missing digest" "UV_VERSION=0.13.13\n"
bad_pins "missing version" "UV_X86_64_LINUX_GNU_SHA256=${digest}\n"
bad_pins "duplicate key" "UV_VERSION=0.13.13\nUV_VERSION=0.13.12\nUV_X86_64_LINUX_GNU_SHA256=${digest}\n"
bad_pins "version with a path" "UV_VERSION=../0.13.13\nUV_X86_64_LINUX_GNU_SHA256=${digest}\n"
run "${work}/d3" "${work}/does-not-exist.env"
expect_fail "missing pins file"

# Destination checks.
mkdir -p "${work}/d4" "${work}/elsewhere"
ln -s "${work}/elsewhere/uv" "${work}/d4/uv"
run "${work}/d4" "${work}/pins-good.env"
expect_fail "symlink as uv is refused"
[[ ! -s "$STUB_LOG" && ! -e "${work}/elsewhere/uv" ]] && ok "  nothing downloaded or written through the link" || fail "  symlink handling"
mkdir -p "${work}/d5/uv"
run "${work}/d5" "${work}/pins-good.env"
expect_fail "directory as uv is refused"
mkdir -p "${work}/d6" && echo x >"${work}/d6/python"
run "${work}/d6" "${work}/pins-good.env"
expect_fail "foreign file in the destination is refused"
ln -s "${work}/elsewhere" "${work}/d7"
run "${work}/d7" "${work}/pins-good.env"
expect_fail "symlinked destination is refused"

# Exact version comparison: the binary's own report must equal the pin.
for line in "uv 0.13.130 (x)" "uv 0.13.1 (x)" "xuv 0.13.13 (x)" "uv 0.13.12 (x)" "uv"; do
  make_tarball "$line" "$STUB_TARBALL"
  make_pins 0.13.13 "$(sha256sum "$STUB_TARBALL" | awk '{print $1}')" "${work}/pins-ver.env"
  run "${work}/d8" "${work}/pins-ver.env"
  expect_fail "binary reporting '${line}' is rejected"
  rm -rf "${work}/d8"
done

echo
if [[ "$failures" -ne 0 ]]; then
  echo "${failures} check(s) failed"
  exit 1
fi
echo "all checks passed"
