#!/usr/bin/env bash

##############################################################################
# Offline negative tests for the REAL installer script install-ci-tool.sh
# (test-download-verified.sh covers download-verified.sh, and test-install-uv.sh the uv installer).
# They guard against changes that silently drop verification:
#
#   install-ci-tool.sh  - a pins copy with ONE digest character changed must
#                         exit 4 and leave no binary; a duplicated pin key must
#                         fail closed; curl is invoked with -q first.
#
# No production test hooks are used. The network is replaced by a stub `curl`
# placed first on PATH (it serves a local fixture and records its arguments).
# The scripts are run from the directory this test lives in, so a mutated copy
# of the whole .github tree can be tested by running its copy of this file.
#
# Usage: .github/scripts/tests/test-installers.sh
##############################################################################

set -o nounset
set -o errexit
set -E
set -o pipefail

tests_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
scripts="$(cd -- "${tests_dir}/.." && pwd)"
real_pins="${scripts}/../ci-tools/pins.env"
install_tool="${scripts}/install-ci-tool.sh"

work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
failures=0

sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | awk '{print $1}'; else shasum -a 256 "$1" | awk '{print $1}'; fi
}

# check <name> <expected-exit-code> <command...>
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
assert_present() {
  if [[ -e "$2" ]]; then
    echo "  ok   $1"
  else
    echo "  FAIL $1: $2 is missing"
    failures=$((failures + 1))
  fi
}
assert_equal() {
  if [[ "$2" == "$3" ]]; then
    echo "  ok   $1"
  else
    echo "  FAIL $1: expected '$3', got '$2'"
    failures=$((failures + 1))
  fi
}

# Flip the last hex character of a digest (always yields a different digest).
flip_last() {
  local d="$1" last
  last="${d: -1}"
  if [[ "$last" == "0" ]]; then last="1"; else last="0"; fi
  printf '%s%s' "${d%?}" "$last"
}

##############################################################################
echo "install-ci-tool.sh (stub curl on PATH):"

# Stub curl: records its arguments (one per line) and serves $FIXTURE at --output (or -o).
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

fixture="${work}/fixture-binary"
printf '#!/bin/sh\necho fixture\n' >"$fixture"
fixture_digest="$(sha256_of "$fixture")"
export FIXTURE="$fixture"
export CURL_ARGS_LOG="${work}/curl-args.log"

# pins copy whose k3d digest matches the fixture (positive control) ...
pins_good="${work}/pins-good.env"
sed -e "s/^K3D_LINUX_AMD64_SHA256=.*/K3D_LINUX_AMD64_SHA256=${fixture_digest}/" \
  -e "s/^KUBECTL_LINUX_AMD64_SHA256=.*/KUBECTL_LINUX_AMD64_SHA256=${fixture_digest}/" "$real_pins" >"$pins_good"
# ... and copies with one digit changed (last, first character).
pins_flip_last="${work}/pins-flip-last.env"
sed "s/^K3D_LINUX_AMD64_SHA256=.*/K3D_LINUX_AMD64_SHA256=$(flip_last "$fixture_digest")/" "$real_pins" >"$pins_flip_last"
pins_flip_first="${work}/pins-flip-first.env"
first="${fixture_digest:0:1}"
if [[ "$first" == "0" ]]; then first="1"; else first="0"; fi
sed "s/^K3D_LINUX_AMD64_SHA256=.*/K3D_LINUX_AMD64_SHA256=${first}${fixture_digest:1}/" "$real_pins" >"$pins_flip_first"

run_tool() { PATH="${stub_dir}:${PATH}" "$install_tool" "$@" --no-platform-check; }

rm -f "$CURL_ARGS_LOG"
check "positive control: matching digest installs k3d" 0 run_tool k3d --bin-dir "${work}/bin-ok" --pins "$pins_good"
assert_present "positive control: binary installed" "${work}/bin-ok/k3d"
assert_equal "curl is called with -q first (ignores ~/.curlrc)" "$(head -n 1 "$CURL_ARGS_LOG")" "-q"
k3d_version="$(sed -n 's/^K3D_VERSION=//p' "$real_pins")"
assert_equal "download URL is the fixed-version release URL" "$(tail -n 1 "$CURL_ARGS_LOG")" \
  "https://github.com/k3d-io/k3d/releases/download/${k3d_version}/k3d-linux-amd64"

# curl argv and the exact URLs, derived from the committed pins (a "release/stable/" or other URL
# change must be caught). The URL is the last argument and follows "--".
assert_equal "curl: -- directly precedes the URL" "$(tail -n 2 "$CURL_ARGS_LOG" | head -n 1)" "--"
for flag in --fail --tlsv1.2; do
  if grep -qx -- "$flag" "$CURL_ARGS_LOG"; then echo "  ok   curl has ${flag}"; else echo "  FAIL curl lacks ${flag}"; failures=$((failures + 1)); fi
done
for opt in --proto --proto-redir; do
  if grep -x -A1 -- "$opt" "$CURL_ARGS_LOG" | grep -x -- '=https' >/dev/null; then echo "  ok   curl has ${opt} =https"; else echo "  FAIL curl lacks ${opt} =https"; failures=$((failures + 1)); fi
done
kubectl_version="$(sed -n 's/^KUBECTL_VERSION=//p' "$real_pins")"
rm -f "$CURL_ARGS_LOG"
check "positive control: matching digest installs kubectl" 0 run_tool kubectl --bin-dir "${work}/bin-ok" --pins "$pins_good"
assert_present "positive control: kubectl installed" "${work}/bin-ok/kubectl"
assert_equal "kubectl: curl is called with -q first" "$(head -n 1 "$CURL_ARGS_LOG")" "-q"
assert_equal "kubectl: download URL is the fixed-version release URL" "$(tail -n 1 "$CURL_ARGS_LOG")" \
  "https://dl.k8s.io/release/${kubectl_version}/bin/linux/amd64/kubectl"
assert_equal "kubectl: -- directly precedes the URL" "$(tail -n 2 "$CURL_ARGS_LOG" | head -n 1)" "--"

# Post-install version check (it only runs on a linux/amd64 host): a stub uname makes any host
# look like one, and the "k3d" served by the stub curl is a shell script that prints a version.
uname_stub="${work}/uname-stub"
mkdir -p "$uname_stub"
cat >"${uname_stub}/uname" <<'EOF'
#!/bin/sh
case "$1" in
  -s) echo Linux ;;
  -m) echo x86_64 ;;
  *) echo Linux ;;
esac
EOF
chmod +x "${uname_stub}/uname"
# make_k3d_stub <reported-version>: serves a script printing "k3d version <v>" and a pins copy with its digest.
make_k3d_stub() {
  printf '#!/bin/sh\necho "k3d version %s"\necho "k3s version v1.31.0-k3s1 (default)"\n' "$1" >"${work}/k3d-stub"
  sed "s/^K3D_LINUX_AMD64_SHA256=.*/K3D_LINUX_AMD64_SHA256=$(sha256_of "${work}/k3d-stub")/" "$real_pins" >"${work}/pins-k3d-stub.env"
}
run_tool_linux() { FIXTURE="${work}/k3d-stub" PATH="${uname_stub}:${stub_dir}:${PATH}" "$install_tool" "$@"; }
make_k3d_stub "v0.0.1-not-the-pin"
check "k3d reporting a different version than pinned fails" 1 run_tool_linux k3d --bin-dir "${work}/bin-ver-bad" --pins "${work}/pins-k3d-stub.env"
cp "${work}/out.log" "${work}/ver-bad.log"
check "k3d version mismatch: message names both versions" 0 grep -q "reports version v0.0.1-not-the-pin, expected ${k3d_version}" "${work}/ver-bad.log"
make_k3d_stub "$k3d_version"
check "k3d reporting the pinned version succeeds" 0 run_tool_linux k3d --bin-dir "${work}/bin-ver-ok" --pins "${work}/pins-k3d-stub.env"
make_k3d_stub "${k3d_version}0"
check "k3d reporting the pinned version plus a suffix fails" 1 run_tool_linux k3d --bin-dir "${work}/bin-ver-suffix" --pins "${work}/pins-k3d-stub.env"

check "pins copy, last digit changed: exit 4" 4 run_tool k3d --bin-dir "${work}/bin-flip-last" --pins "$pins_flip_last"
assert_absent "last digit changed: no binary at install path" "${work}/bin-flip-last/k3d"
check "pins copy, first digit changed: exit 4" 4 run_tool k3d --bin-dir "${work}/bin-flip-first" --pins "$pins_flip_first"
assert_absent "first digit changed: no binary at install path" "${work}/bin-flip-first/k3d"
# The committed digests never match the fixture content either.
check "committed pins.env vs. different content: exit 4" 4 run_tool k3d --bin-dir "${work}/bin-real" --pins "$real_pins"
assert_absent "committed pins.env: no binary at install path" "${work}/bin-real/k3d"
check "kubectl: committed pins.env vs. different content: exit 4" 4 run_tool kubectl --bin-dir "${work}/bin-real" --pins "$real_pins"
assert_absent "kubectl: no binary at install path" "${work}/bin-real/kubectl"

# A duplicated key later in the file must not silently override the reviewed pin.
pins_dup="${work}/pins-dup.env"
{ cat "$pins_good"; printf 'K3D_LINUX_AMD64_SHA256=%s\n' "$fixture_digest"; } >"$pins_dup"
rm -f "$CURL_ARGS_LOG"
check "duplicate digest key fails closed" 1 run_tool k3d --bin-dir "${work}/bin-dup" --pins "$pins_dup"
assert_absent "duplicate key: nothing downloaded" "$CURL_ARGS_LOG"
assert_absent "duplicate key: no binary at install path" "${work}/bin-dup/k3d"
pins_dupver="${work}/pins-dupver.env"
{ cat "$pins_good"; printf 'K3D_VERSION=v9.9.9\n'; } >"$pins_dupver"
check "duplicate version key fails closed" 1 run_tool k3d --bin-dir "${work}/bin-dupver" --pins "$pins_dupver"
assert_absent "duplicate version key: no binary at install path" "${work}/bin-dupver/k3d"

# The bin directory goes on PATH ahead of /usr/local/bin: it may only hold k3d and kubectl regular
# files (and the one that is not being installed must still match its pin).
echo "install-ci-tool.sh (pre-existing bin directory):"
expect_bin_refused() { # <name> <dir>: exit 1, nothing downloaded
  local had_k3d=0
  if [[ -e "$2/k3d" || -L "$2/k3d" ]]; then had_k3d=1; fi
  rm -f "$CURL_ARGS_LOG"
  check "$1: refused" 1 run_tool k3d --bin-dir "$2" --pins "$pins_good"
  assert_absent "$1: nothing downloaded" "$CURL_ARGS_LOG"
  if [[ "$had_k3d" -eq 0 ]]; then assert_absent "$1: k3d not installed" "$2/k3d"; fi
}
mkdir -p "${work}/bin-extra"
printf '#!/bin/sh\necho planted\n' >"${work}/bin-extra/python3"
expect_bin_refused "unexpected executable (python3) in the bin dir" "${work}/bin-extra"
expect_bin_refused "unexpected executable (python3) in the bin dir, message" "${work}/bin-extra"
cp "${work}/out.log" "${work}/bin-extra.log"
check "the refusal names the unexpected entry" 0 grep -q "unexpected entry in ${work}/bin-extra: python3" "${work}/bin-extra.log"
mkdir -p "${work}/bin-hidden"
printf 'x\n' >"${work}/bin-hidden/.hidden"
expect_bin_refused "hidden file in the bin dir" "${work}/bin-hidden"
mkdir -p "${work}/bin-dir-entry/kubectl"
expect_bin_refused "directory named kubectl in the bin dir" "${work}/bin-dir-entry"
mkdir -p "${work}/bin-link-entry"
ln -s /bin/sh "${work}/bin-link-entry/k3d"
expect_bin_refused "symlink named k3d in the bin dir" "${work}/bin-link-entry"
mkdir -p "${work}/real-bin"
ln -s "${work}/real-bin" "${work}/bin-is-link"
expect_bin_refused "bin dir that is a symlink" "${work}/bin-is-link"
printf 'x\n' >"${work}/bin-is-file"
expect_bin_refused "bin dir that is a file" "${work}/bin-is-file"
mkdir -p "${work}/bin-bad-kubectl"
printf '#!/bin/sh\necho planted kubectl\n' >"${work}/bin-bad-kubectl/kubectl"
expect_bin_refused "kubectl that does not match its pin while installing k3d" "${work}/bin-bad-kubectl"
assert_equal "the unexpected kubectl was left untouched" "$(cat "${work}/bin-bad-kubectl/kubectl")" "$(printf '#!/bin/sh\necho planted kubectl')"
# Positive controls: an empty directory and a directory with the other pinned tool are accepted.
mkdir -p "${work}/bin-empty"
check "an empty existing bin dir is accepted" 0 run_tool k3d --bin-dir "${work}/bin-empty" --pins "$pins_good"
check "a bin dir holding the other pinned tool is accepted (k3d then kubectl)" 0 run_tool kubectl --bin-dir "${work}/bin-empty" --pins "$pins_good"
check "re-running an install in a populated bin dir works" 0 run_tool k3d --bin-dir "${work}/bin-empty" --pins "$pins_good"

if ((failures > 0)); then
  echo "FAILED: ${failures} check(s)."
  exit 1
fi
echo "All installer tests passed."
