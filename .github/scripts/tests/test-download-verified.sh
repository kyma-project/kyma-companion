#!/usr/bin/env bash

##############################################################################
# Offline tests for the digest verification helpers. They run the REAL scripts
# with a stub `curl` first on PATH that serves a local payload (no production test
# hook exists: download-verified.sh always uses --proto =https), and assert that on a digest mismatch, a missing digest or a download failure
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

# Stub curl: serves $FIXTURE at --output (or -o), unless the URL contains "does-not-exist"
# (then it fails like curl --fail does with a 404: exit 22).
orig_path="$PATH"
curl_stub="${work}/curl-stub"
mkdir -p "$curl_stub"
cat >"${curl_stub}/curl" <<'EOF'
#!/bin/sh
out=""
prev=""
last=""
for a in "$@"; do
  if [ "$prev" = "--output" ] || [ "$prev" = "-o" ]; then out="$a"; fi
  prev="$a"
  last="$a"
done
case "$last" in
  *does-not-exist*) echo "curl: (22) The requested URL returned error: 404" >&2; exit 22 ;;
esac
cp "$FIXTURE" "$out"
EOF
chmod +x "${curl_stub}/curl"
export FIXTURE="$payload"
export PATH="${curl_stub}:${PATH}"
url="https://example.invalid/payload.sh"
missing_url="https://example.invalid/does-not-exist"

# The destination directory must exist (the script does not create it).
for d in out-mismatch out-msg out-empty out-noarg out-bad out-dlfail out-proto out-ok out-near-63 out-near-0 out-near-31; do
  mkdir -p "${work}/${d}"
done
assert_equal() {
  if [[ "$2" == "$3" ]]; then
    echo "  ok   $1"
  else
    echo "  FAIL $1: expected '$3', got '$2'"
    failures=$((failures + 1))
  fi
}
assert_present() {
  if [[ -e "$2" ]]; then
    echo "  ok   $1"
  else
    echo "  FAIL $1: $2 is missing"
    failures=$((failures + 1))
  fi
}

echo "download-verified.sh:"
# Download followed by execution, like the CI steps do: execution must not be reached.
rm -f "$marker"
check "digest mismatch fails" 4 bash -c '"$1" --url "$2" --sha256 "$3" --output "$4" && "$4"' _ "$dl" "$url" "$wrong_digest" "${work}/out-mismatch/tool"
assert_absent "mismatch: nothing left at destination" "${work}/out-mismatch/tool"
assert_absent "mismatch: payload was not executed" "$marker"
assert_equal "mismatch: no temp files left in the destination directory" "$(ls -A "${work}/out-mismatch")" ""
check "download failure (temp dir cleanup)" 3 "$dl" --url "$missing_url" --sha256 "$good_digest" --output "${work}/out-dlfail/tool"
assert_equal "download failure: no temp files left in the destination directory" "$(ls -A "${work}/out-dlfail")" ""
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

check "download failure fails" 3 bash -c '"$1" --url "$2" --sha256 "$3" --output "$4" && "$4"' _ "$dl" "$missing_url" "$good_digest" "${work}/out-dlfail/tool"
assert_absent "download failure: nothing left at destination" "${work}/out-dlfail/tool"
assert_absent "download failure: payload was not executed" "$marker"

# With the REAL curl (the stub is taken off PATH) non-HTTPS URLs are refused: --proto =https is
# unconditional (there is no environment variable that widens it).
check "non-https URL is refused (real curl)" 3 env PATH="$orig_path" "$dl" --url "file://${payload}" --sha256 "$good_digest" --output "${work}/out-proto/tool"
assert_absent "non-https: nothing left at destination" "${work}/out-proto/tool"
check "non-https URL is refused (real curl), also with a widening variable set" 3 env PATH="$orig_path" CI_DOWNLOAD_ALLOWED_PROTOCOLS="=https,file" "$dl" --url "file://${payload}" --sha256 "$good_digest" --output "${work}/out-proto/tool"
assert_absent "non-https with the variable set: nothing left at destination" "${work}/out-proto/tool"
if grep -q 'CI_DOWNLOAD_ALLOWED_PROTOCOLS' "$dl"; then
  echo "  FAIL download-verified.sh still reads CI_DOWNLOAD_ALLOWED_PROTOCOLS"; failures=$((failures + 1))
else
  echo "  ok   download-verified.sh has no protocol override variable"
fi

check "matching digest succeeds and file is usable" 0 bash -c '"$1" --url "$2" --sha256 "$3" --output "$4" && "$4"' _ "$dl" "$url" "$good_digest" "${work}/out-ok/tool"
if [[ -e "$marker" ]]; then echo "  ok   success: payload executed only after verification"; else echo "  FAIL success: payload not executed"; failures=$((failures + 1)); fi

echo "download-verified.sh (output path checks):"
# An existing directory, a symlink to a directory or file, or a missing parent must be refused
# (exit 2) before anything is downloaded; the file must not land inside/outside the target.
mkdir -p "${work}/out-path/dir-target" "${work}/out-path/linked-dir"
check "output is an existing directory: refused" 2 "$dl" --url "$url" --sha256 "$good_digest" --output "${work}/out-path/dir-target"
assert_equal "output directory: nothing was put inside it" "$(ls -A "${work}/out-path/dir-target")" ""
ln -s "${work}/out-path/linked-dir" "${work}/out-path/link-to-dir"
check "output is a symlink to a directory: refused" 2 "$dl" --url "$url" --sha256 "$good_digest" --output "${work}/out-path/link-to-dir"
assert_equal "symlinked directory: nothing was put inside it" "$(ls -A "${work}/out-path/linked-dir")" ""
printf 'original' >"${work}/out-path/victim"
ln -s "${work}/out-path/victim" "${work}/out-path/link-to-file"
check "output is a symlink to a file: refused" 2 "$dl" --url "$url" --sha256 "$good_digest" --output "${work}/out-path/link-to-file"
assert_equal "symlink target file is unchanged" "$(cat "${work}/out-path/victim")" "original"
ln -s "${work}/out-path/does-not-exist" "${work}/out-path/dangling"
check "output is a dangling symlink: refused" 2 "$dl" --url "$url" --sha256 "$good_digest" --output "${work}/out-path/dangling"
assert_absent "dangling symlink: target was not created" "${work}/out-path/does-not-exist"
check "output parent directory does not exist: refused" 2 "$dl" --url "$url" --sha256 "$good_digest" --output "${work}/out-path/no-such-dir/tool"
assert_absent "missing parent: not created" "${work}/out-path/no-such-dir"
printf 'old content' >"${work}/out-path/existing"
check "an existing regular file is replaced" 0 "$dl" --url "$url" --sha256 "$good_digest" --output "${work}/out-path/existing"
assert_equal "replaced file has the verified content" "$(cmp -s "${work}/out-path/existing" "$payload" && echo same)" "same"

##############################################################################
echo "download-verified.sh (stub curl and hash tool on PATH):"
stub_dir="${work}/stub"
mkdir -p "$stub_dir"
cat >"${stub_dir}/curl" <<'EOF'
#!/bin/sh
printf '%s\n' "$@" >"$CURL_ARGS_LOG"
out=""
prev=""
for a in "$@"; do
  if [ "$prev" = "--output" ] || [ "$prev" = "-o" ]; then out="$a"; fi
  prev="$a"
done
cp "$FIXTURE" "$out"
EOF
chmod +x "${stub_dir}/curl"
# Hash tool stubs: fail if the final output path exists while the payload is being hashed, i.e.
# if the file is placed at --output before it is verified.
for tool in sha256sum shasum; do
  cat >"${stub_dir}/${tool}" <<'EOF'
#!/bin/sh
if [ -e "$WATCH_OUTPUT" ] || [ -L "$WATCH_OUTPUT" ]; then
  echo "stub hash tool: output path exists at hashing time: $WATCH_OUTPUT" >&2
  exit 99
fi
if [ -n "$REAL_SHA256SUM" ]; then exec "$REAL_SHA256SUM" "$@"; fi
exec "$REAL_SHASUM" -a 256 "$@"
EOF
  chmod +x "${stub_dir}/${tool}"
done
REAL_SHA256SUM="$(command -v sha256sum || true)"
REAL_SHASUM="$(command -v shasum || true)"
export REAL_SHA256SUM REAL_SHASUM
export CURL_ARGS_LOG="${work}/curl-args.log"
stub_url="https://example.invalid/tool"
mkdir -p "${work}/out-stub"
export WATCH_OUTPUT="${work}/out-stub/tool"

rm -f "$CURL_ARGS_LOG"
check "stubbed download with matching digest succeeds (nothing at --output while hashing)" 0 \
  env PATH="${stub_dir}:${PATH}" "$dl" --url "$stub_url" --sha256 "$good_digest" --output "$WATCH_OUTPUT"
assert_present "stubbed download: file installed after verification" "$WATCH_OUTPUT"

# curl argv: -q first, --fail, https-only protocols, TLS 1.2+, and the URL after "--".
args_log="$(cat "$CURL_ARGS_LOG")"
assert_equal "curl: -q is the first argument" "$(head -n 1 "$CURL_ARGS_LOG")" "-q"
assert_equal "curl: the URL is the last argument" "$(tail -n 1 "$CURL_ARGS_LOG")" "$stub_url"
assert_equal "curl: -- directly precedes the URL" "$(tail -n 2 "$CURL_ARGS_LOG" | head -n 1)" "--"
for flag in --fail --tlsv1.2; do
  if grep -qx -- "$flag" "$CURL_ARGS_LOG"; then echo "  ok   curl has ${flag}"; else echo "  FAIL curl lacks ${flag}: ${args_log}"; failures=$((failures + 1)); fi
done
for opt in --proto --proto-redir; do
  if grep -x -A1 -- "$opt" "$CURL_ARGS_LOG" | grep -x -- '=https' >/dev/null; then echo "  ok   curl has ${opt} =https"; else echo "  FAIL curl lacks ${opt} =https: ${args_log}"; failures=$((failures + 1)); fi
done

rm -rf "${work}/out-stub"
mkdir -p "${work}/out-stub"
check "stubbed download with wrong digest: exit 4" 4 \
  env PATH="${stub_dir}:${PATH}" "$dl" --url "$stub_url" --sha256 "$wrong_digest" --output "$WATCH_OUTPUT"
assert_absent "stubbed mismatch: nothing at destination" "$WATCH_OUTPUT"
assert_equal "stubbed mismatch: no temp files left in the destination directory" "$(ls -A "${work}/out-stub")" ""
unset WATCH_OUTPUT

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
