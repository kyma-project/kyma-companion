#!/usr/bin/env bash

##############################################################################
# Offline tests for the digest verification helpers. They run the REAL scripts
# against local file:// payloads (CI_DOWNLOAD_ALLOWED_PROTOCOLS is the test hook)
# and assert that on a digest mismatch, a missing digest or a download failure
# the job fails BEFORE the payload could be executed, and that nothing is left
# at the destination path.
#
# See also test-installers.sh (install-ci-tool.sh / install-poetry.sh).
#
# Usage: .github/scripts/tests/test-download-verified.sh
##############################################################################

set -o nounset
set -o errexit
set -E
set -o pipefail

tests_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
scripts="$(cd -- "${tests_dir}/.." && pwd)"
dl="${scripts}/download-verified.sh"
install_tool="${scripts}/install-ci-tool.sh"
install_poetry="${scripts}/install-poetry.sh"

work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
failures=0

sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | awk '{print $1}'; else shasum -a 256 "$1" | awk '{print $1}'; fi
}

# The payload is a harmless script that records that it was executed.
marker="${work}/PAYLOAD_EXECUTED"
payload="${work}/payload.sh"
printf '#!/bin/sh\ntouch "%s"\n' "$marker" >"$payload"
good_digest="$(sha256_of "$payload")"
wrong_digest="$(printf 'not the payload' | { if command -v sha256sum >/dev/null 2>&1; then sha256sum; else shasum -a 256; fi; } | awk '{print $1}')"

# check <name> <expected-exit-code> <command...>: run, compare the exit code.
check() {
  local name="$1" expected="$2" rc=0
  shift 2
  "$@" >"${work}/out.log" 2>&1 || rc=$?
  if [[ "$rc" -eq "$expected" ]]; then
    echo "  ok   ${name} (exit ${rc})"
  else
    echo "  FAIL ${name}: expected exit ${expected}, got ${rc}"
    sed 's/^/       /' "${work}/out.log"
    failures=$((failures + 1))
  fi
}
assert_absent() {
  if [[ -e "$2" ]]; then
    echo "  FAIL $1: $2 exists"
    failures=$((failures + 1))
  else
    echo "  ok   $1"
  fi
}

export CI_DOWNLOAD_ALLOWED_PROTOCOLS="=https,file"
url="file://${payload}"

echo "download-verified.sh:"
# Download followed by execution, like the CI steps do: execution must not be reached.
rm -f "$marker"
check "digest mismatch fails" 4 bash -c '"$1" --url "$2" --sha256 "$3" --output "$4" && "$4"' _ "$dl" "$url" "$wrong_digest" "${work}/out-mismatch/tool"
assert_absent "mismatch: nothing left at destination" "${work}/out-mismatch/tool"
assert_absent "mismatch: payload was not executed" "$marker"
"$dl" --url "$url" --sha256 "$wrong_digest" --output "${work}/out-msg/tool" >"${work}/msg.log" 2>&1 || true
check "mismatch message names both digests" 0 grep -q "expected ${wrong_digest}, got ${good_digest}" "${work}/msg.log"

# Near-miss digests: a single changed hex character (last, first, middle) must still be a mismatch,
# so a prefix or partial comparison is caught.
for pos in 63 0 31; do
  c="${good_digest:pos:1}"
  if [[ "$c" == "0" ]]; then c="1"; else c="0"; fi
  near_miss="${good_digest:0:pos}${c}${good_digest:pos+1}"
  rm -f "$marker"
  check "near-miss digest (char ${pos} changed) fails" 4 bash -c '"$1" --url "$2" --sha256 "$3" --output "$4" && "$4"' _ "$dl" "$url" "$near_miss" "${work}/out-near-${pos}/tool"
  assert_absent "near-miss (char ${pos}): nothing left at destination" "${work}/out-near-${pos}/tool"
  assert_absent "near-miss (char ${pos}): payload was not executed" "$marker"
done

check "missing digest fails (empty)" 2 bash -c '"$1" --url "$2" --sha256 "" --output "$3" && "$3"' _ "$dl" "$url" "${work}/out-empty/tool"
assert_absent "missing digest: nothing left at destination" "${work}/out-empty/tool"
assert_absent "missing digest: payload was not executed" "$marker"
check "missing --sha256 argument fails" 2 "$dl" --url "$url" --output "${work}/out-noarg/tool"
check "malformed digest fails" 2 "$dl" --url "$url" --sha256 "abc123" --output "${work}/out-bad/tool"

check "download failure fails" 3 bash -c '"$1" --url "$2" --sha256 "$3" --output "$4" && "$4"' _ "$dl" "file://${work}/does-not-exist" "$good_digest" "${work}/out-dlfail/tool"
assert_absent "download failure: nothing left at destination" "${work}/out-dlfail/tool"
assert_absent "download failure: payload was not executed" "$marker"

check "non-https URL is refused by default" 3 env -u CI_DOWNLOAD_ALLOWED_PROTOCOLS "$dl" --url "$url" --sha256 "$good_digest" --output "${work}/out-proto/tool"
assert_absent "non-https: nothing left at destination" "${work}/out-proto/tool"

check "matching digest succeeds and file is usable" 0 bash -c '"$1" --url "$2" --sha256 "$3" --output "$4" && "$4"' _ "$dl" "$url" "$good_digest" "${work}/out-ok/tool"
if [[ -e "$marker" ]]; then echo "  ok   success: payload executed only after verification"; else echo "  FAIL success: payload not executed"; failures=$((failures + 1)); fi

echo "install-ci-tool.sh:"
pins_nodigest="${work}/pins-nodigest.env"
printf 'K3D_VERSION=v5.9.0\nKUBECTL_VERSION=v1.31.0\n' >"$pins_nodigest"
check "k3d without committed digest fails before download" 1 "$install_tool" k3d --bin-dir "${work}/bin1" --pins "$pins_nodigest" --no-platform-check
check "kubectl without committed digest fails before download" 1 "$install_tool" kubectl --bin-dir "${work}/bin1" --pins "$pins_nodigest" --no-platform-check
assert_absent "no binary installed without digest" "${work}/bin1/k3d"
pins_badver="${work}/pins-badver.env"
printf 'K3D_VERSION=latest\nK3D_LINUX_AMD64_SHA256=%s\n' "$good_digest" >"$pins_badver"
check "non-fixed version is rejected" 1 "$install_tool" k3d --bin-dir "${work}/bin2" --pins "$pins_badver" --no-platform-check
check "unsupported tool is rejected" 1 "$install_tool" helm --bin-dir "${work}/bin3" --no-platform-check
if [[ "$(uname -s)/$(uname -m)" != "Linux/x86_64" ]]; then
  check "unsupported platform fails clearly" 1 "$install_tool" k3d --bin-dir "${work}/bin4"
fi

echo "install-poetry.sh:"
printf 'poetry==2.5.1\n' >"${work}/req-nohash.txt"
check "requirements without hashes are rejected" 1 "$install_poetry" --venv-dir "${work}/venv1" --requirements "${work}/req-nohash.txt"
assert_absent "no venv created without hashes" "${work}/venv1"
printf 'requests==2.0.0 \\\n    --hash=sha256:%s\n' "$good_digest" >"${work}/req-nopoetry.txt"
check "requirements without a Poetry pin are rejected" 1 "$install_poetry" --venv-dir "${work}/venv2" --requirements "${work}/req-nopoetry.txt"
assert_absent "no venv created without Poetry pin" "${work}/venv2"

if ((failures > 0)); then
  echo "FAILED: ${failures} check(s)."
  exit 1
fi
echo "All verification tests passed."
