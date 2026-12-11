#!/usr/bin/env bash

##############################################################################
# Offline negative tests for the REAL installer scripts install-ci-tool.sh and
# install-poetry.sh (test-download-verified.sh covers download-verified.sh).
# They guard against changes that silently drop verification:
#
#   install-ci-tool.sh  - a pins copy with ONE digest character changed must
#                         exit 4 and leave no binary; a duplicated pin key must
#                         fail closed; curl is invoked with -q first.
#   install-poetry.sh   - a requirements copy with a flipped hash must make pip
#                         fail and leave no poetry; the version check is an
#                         exact comparison; the pip invocation keeps
#                         --require-hashes/--only-binary and has no index flags.
#
# No production test hooks are used. The network is replaced by
#   - a stub `curl` placed first on PATH (it serves a local fixture and records
#     its arguments), and
#   - a requirements copy that points pip at a local directory holding a tiny
#     fake "poetry" wheel (--no-index/--find-links are requirement-file options;
#     the script's own pip flags are unchanged).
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
install_poetry="${scripts}/install-poetry.sh"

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

##############################################################################
echo "install-poetry.sh (local fake wheel, no network):"

wheel_dir="${work}/wheels"
mkdir -p "$wheel_dir"
wheel="${wheel_dir}/poetry-2.5.1-py3-none-any.whl"
# Minimal valid wheel whose "poetry" console script prints $FAKE_POETRY_VERSION.
python3 -I - "$wheel" <<'EOF'
import sys, zipfile
files = {
    "fakepoetry.py": "import os, sys\n\ndef main():\n    print('Poetry (version %s)' % os.environ.get('FAKE_POETRY_VERSION', '2.5.1'))\n",
    "poetry-2.5.1.dist-info/METADATA": "Metadata-Version: 2.1\nName: poetry\nVersion: 2.5.1\n",
    "poetry-2.5.1.dist-info/WHEEL": "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    "poetry-2.5.1.dist-info/entry_points.txt": "[console_scripts]\npoetry = fakepoetry:main\n",
    "poetry-2.5.1.dist-info/RECORD": "",
}
with zipfile.ZipFile(sys.argv[1], "w") as z:
    for name, content in files.items():
        z.writestr(name, content)
EOF
wheel_digest="$(sha256_of "$wheel")"

# write_req <file> <hash>: requirements for the fake wheel from the local directory.
write_req() {
  printf -- '--no-index\n--find-links %s\npoetry==2.5.1 \\\n    --hash=sha256:%s\n' "$wheel_dir" "$2" >"$1"
}
req_good="${work}/req-good.txt"
req_flip="${work}/req-flip.txt"
req_flip_first="${work}/req-flip-first.txt"
write_req "$req_good" "$wheel_digest"
write_req "$req_flip" "$(flip_last "$wheel_digest")"
first="${wheel_digest:0:1}"
if [[ "$first" == "0" ]]; then first="1"; else first="0"; fi
write_req "$req_flip_first" "${first}${wheel_digest:1}"

check "positive control: matching hash installs poetry" 0 "$install_poetry" --venv-dir "${work}/venv-ok" --requirements "$req_good"
assert_present "positive control: poetry installed" "${work}/venv-ok/bin/poetry"

check "flipped last hash character: install fails" 1 "$install_poetry" --venv-dir "${work}/venv-flip" --requirements "$req_flip"
assert_absent "flipped hash: no poetry installed" "${work}/venv-flip/bin/poetry"
cp "${work}/out.log" "${work}/flip.log"
check "flipped hash: pip names the hash mismatch" 0 grep -q "DO NOT MATCH THE HASHES" "${work}/flip.log"
check "flipped first hash character: install fails" 1 "$install_poetry" --venv-dir "${work}/venv-flip-first" --requirements "$req_flip_first"
assert_absent "flipped first hash: no poetry installed" "${work}/venv-flip-first/bin/poetry"

# An unhashed extra requirement must be rejected (hash-checking mode for everything).
req_unhashed="${work}/req-unhashed.txt"
{ cat "$req_good"; printf 'otherpkg==1.0.0\n'; } >"$req_unhashed"
check "requirement without hash: install fails" 1 "$install_poetry" --venv-dir "${work}/venv-unhashed" --requirements "$req_unhashed"
assert_absent "unhashed requirement: no poetry installed" "${work}/venv-unhashed/bin/poetry"

# Exact version comparison (the script runs the installed fake poetry with this variable).
check "reported version equal to the pin passes" 0 env FAKE_POETRY_VERSION=2.5.1 "$install_poetry" --venv-dir "${work}/venv-v1" --requirements "$req_good"
check "reported 2.5.10 (pin 2.5.1) fails" 1 env FAKE_POETRY_VERSION=2.5.10 "$install_poetry" --venv-dir "${work}/venv-v2" --requirements "$req_good"
check "reported 12.5.1 (pin 2.5.1) fails" 1 env FAKE_POETRY_VERSION=12.5.1 "$install_poetry" --venv-dir "${work}/venv-v3" --requirements "$req_good"
check "reported 2.5.1.dev0 (pin 2.5.1) fails" 1 env FAKE_POETRY_VERSION=2.5.1.dev0 "$install_poetry" --venv-dir "${work}/venv-v4" --requirements "$req_good"

# Python must not import modules from the working directory (composite action steps run in
# $GITHUB_WORKSPACE, which can be a pull request checkout). The workspace plants
# venv/__main__.py and pip/__main__.py (with an empty __init__.py, so they are regular packages
# that win over the standard library ones) that would write a marker if "python -m venv" /
# "python -m pip" picked them up from the current directory.
echo "install-poetry.sh (planted modules in the working directory):"
planted="${work}/planted-workspace"
planted_marker="${work}/PLANTED_MODULE_RAN"
mkdir -p "${planted}/venv" "${planted}/pip"
for mod in venv pip; do
  : >"${planted}/${mod}/__init__.py"
  printf 'open(%s, "a").write("%s\\n")\n' "'${planted_marker}'" "$mod" >"${planted}/${mod}/__main__.py"
done
rm -f "$planted_marker"
check "planted venv/pip in cwd: install still succeeds" 0 bash -c 'cd "$1" && shift && "$@"' _ "$planted" \
  "$install_poetry" --venv-dir "${work}/venv-planted" --requirements "$req_good"
assert_absent "planted venv/pip modules in cwd were not executed" "$planted_marker"
assert_present "planted cwd: poetry installed" "${work}/venv-planted/bin/poetry"
check "planted venv/pip in cwd: wrong hash is still rejected by pip" 1 bash -c 'cd "$1" && shift && "$@"' _ "$planted" \
  "$install_poetry" --venv-dir "${work}/venv-planted-bad" --requirements "$req_flip"
cp "${work}/out.log" "${work}/planted-bad.log"
check "planted cwd, wrong hash: pip names the hash mismatch" 0 grep -q "DO NOT MATCH THE HASHES" "${work}/planted-bad.log"
assert_absent "planted cwd, wrong hash: planted modules were not executed" "$planted_marker"
assert_absent "planted cwd, wrong hash: no poetry installed" "${work}/venv-planted-bad/bin/poetry"
# Relative --venv-dir/--requirements are resolved against the caller's directory.
cp "$req_good" "${planted}/req-rel.txt"
check "relative --venv-dir and --requirements work" 0 bash -c 'cd "$1" && shift && "$@"' _ "$planted" \
  "$install_poetry" --venv-dir venv-rel --requirements req-rel.txt
assert_present "relative paths: poetry installed below the caller's directory" "${planted}/venv-rel/bin/poetry"
assert_absent "relative paths: planted modules were not executed" "$planted_marker"

# --link-dir exposes ONLY a "poetry" symlink (not python, pip, ... of the venv) and it still runs.
echo "install-poetry.sh (--link-dir):"
check "install with --link-dir succeeds" 0 "$install_poetry" --venv-dir "${work}/venv-link" --requirements "$req_good" --link-dir "${work}/poetry-bin"
assert_equal "link dir contains exactly one entry: poetry" "$(ls -A "${work}/poetry-bin")" "poetry"
if [[ -L "${work}/poetry-bin/poetry" ]]; then echo "  ok   poetry in the link dir is a symlink"; else echo "  FAIL poetry in the link dir is not a symlink"; failures=$((failures + 1)); fi
assert_equal "symlinked poetry runs with the venv interpreter" "$("${work}/poetry-bin/poetry" --version)" "Poetry (version 2.5.1)"
assert_equal "python is not resolvable through the link dir" "$(env PATH="${work}/poetry-bin" /bin/sh -c 'command -v python; command -v python3; command -v pip' || true)" ""
check "relative --link-dir works" 0 bash -c 'cd "$1" && shift && "$@"' _ "$planted" \
  "$install_poetry" --venv-dir venv-rel2 --requirements req-rel.txt --link-dir rel-bin
assert_present "relative --link-dir: poetry symlink created below the caller's directory" "${planted}/rel-bin/poetry"

# Static checks of the pip invocation (flags that cannot be exercised offline).
echo "install-poetry.sh (static pip flag checks):"
pip_cmd="$(awk '
  /-m pip install/ { on = 1 }
  on { line = $0; sub(/\\[[:space:]]*$/, "", line); cmd = cmd " " line }
  on && $0 !~ /\\[[:space:]]*$/ { on = 0 }
  END { print cmd }
' "$install_poetry")"
for flag in "--require-hashes" "--only-binary=:all:" "--isolated" "-I"; do
  if [[ " ${pip_cmd} " == *" ${flag} "* ]]; then
    echo "  ok   pip invocation has ${flag}"
  else
    echo "  FAIL pip invocation lacks ${flag}: ${pip_cmd}"
    failures=$((failures + 1))
  fi
done
for flag in "--index-url" "-i" "--extra-index-url" "--trusted-host" "--find-links" "--no-index"; do
  if grep -qE -- "(^|[[:space:]])${flag}([[:space:]=]|$)" "$install_poetry"; then
    echo "  FAIL install-poetry.sh contains ${flag}"
    failures=$((failures + 1))
  else
    echo "  ok   install-poetry.sh has no ${flag}"
  fi
done

if ((failures > 0)); then
  echo "FAILED: ${failures} check(s)."
  exit 1
fi
echo "All installer tests passed."
