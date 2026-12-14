#!/usr/bin/env bash

##############################################################################
# Offline negative tests for the REAL install-poetry.sh. They guard against
# changes that silently drop verification or isolation:
#   - a requirements copy with a flipped hash must make pip fail and leave no poetry;
#   - the version check is an exact comparison;
#   - the pip invocation keeps --require-hashes/--only-binary and has no index flags;
#   - python always runs isolated (-I) from a clean directory, the virtualenv is always
#     rebuilt from scratch and the link directory may only hold the poetry symlink.
#
# No production test hooks are used and nothing is downloaded: the requirements copies
# point pip at a local directory holding a tiny fake "poetry" wheel (--no-index and
# --find-links are requirement-file options; the script's own pip flags are unchanged).
# The script is run from the directory this test lives in, so a mutated copy of the
# scripts directory can be tested by running its copy of this file.
#
# Usage: .github/scripts/tests/test-install-poetry.sh
##############################################################################

set -o nounset
set -o errexit
set -E
set -o pipefail

tests_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
scripts="$(cd -- "${tests_dir}/.." && pwd)"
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

# A pre-existing virtualenv directory is rebuilt from scratch: a "*.pth" file planted in its
# site-packages would run on every start of its interpreter (also with -I).
echo "install-poetry.sh (stale virtualenv directory):"
stale="${work}/venv-stale"
python3 -I -m venv "$stale"
purelib="$("${stale}/bin/python" -I -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"
pth_marker="${work}/PTH_RAN"
printf 'import os; open(%s, "a").write("pth\\n")\n' "'${pth_marker}'" >"${purelib}/zz-planted.pth"
printf 'stale-state\n' >"${stale}/leftover.txt"
rm -f "$pth_marker"
check "stale venv with a planted .pth: install succeeds" 0 "$install_poetry" --venv-dir "$stale" --requirements "$req_good"
assert_absent "planted .pth in the stale venv did not run" "$pth_marker"
assert_absent "planted .pth file is gone" "${purelib}/zz-planted.pth"
assert_absent "other stale content is gone" "${stale}/leftover.txt"
assert_present "stale venv: poetry installed" "${stale}/bin/poetry"
# A directory that is neither empty nor a virtualenv is never cleared.
mkdir -p "${work}/not-a-venv"
printf 'precious\n' >"${work}/not-a-venv/data.txt"
check "non-empty directory without pyvenv.cfg is refused" 1 "$install_poetry" --venv-dir "${work}/not-a-venv" --requirements "$req_good"
assert_equal "the refused directory is untouched" "$(cat "${work}/not-a-venv/data.txt")" "precious"
mkdir -p "${work}/venv-target"
ln -s "${work}/venv-target" "${work}/venv-symlink"
check "a symlink as the virtualenv directory is refused" 1 "$install_poetry" --venv-dir "${work}/venv-symlink" --requirements "$req_good"
mkdir -p "${work}/empty-venv-dir"
check "an empty existing directory is accepted" 0 "$install_poetry" --venv-dir "${work}/empty-venv-dir" --requirements "$req_good"
# Running the script twice in one job (same directories) must work.
check "first run of two in one job" 0 "$install_poetry" --venv-dir "${work}/venv-twice" --requirements "$req_good" --link-dir "${work}/twice-bin"
check "second run in the same job (same venv and link dir)" 0 "$install_poetry" --venv-dir "${work}/venv-twice" --requirements "$req_good" --link-dir "${work}/twice-bin"
assert_equal "after two runs the link dir holds only poetry" "$(ls -A "${work}/twice-bin")" "poetry"
assert_equal "after two runs poetry through the link works" "$("${work}/twice-bin/poetry" --version)" "Poetry (version 2.5.1)"
assert_equal "after two runs the link points into the venv" "$(readlink "${work}/twice-bin/poetry")" "${work}/venv-twice/bin/poetry"
# The link directory is on PATH: anything but the poetry symlink is refused before anything is built.
mkdir -p "${work}/link-extra"
printf '#!/bin/sh\necho planted\n' >"${work}/link-extra/pip"
check "unexpected file in the link dir is refused" 1 "$install_poetry" --venv-dir "${work}/venv-link-extra" --requirements "$req_good" --link-dir "${work}/link-extra"
assert_absent "link dir with an unexpected file: no venv was created" "${work}/venv-link-extra"
mkdir -p "${work}/link-regular"
printf '#!/bin/sh\necho planted\n' >"${work}/link-regular/poetry"
check "a regular file named poetry in the link dir is refused" 1 "$install_poetry" --venv-dir "${work}/venv-link-regular" --requirements "$req_good" --link-dir "${work}/link-regular"
ln -s "${work}/venv-target" "${work}/link-symlink"
check "a symlink as the link dir is refused" 1 "$install_poetry" --venv-dir "${work}/venv-link-symlink" --requirements "$req_good" --link-dir "${work}/link-symlink"

# Each layer of the Python isolation on its own. "-I" is exercised with PYTHONPATH (an isolated
# interpreter ignores it; planted venv/pip packages would write the marker) for both python calls.
echo "install-poetry.sh (isolation layers: -I and the clean working directory):"
rm -f "$planted_marker"
check "PYTHONPATH with planted venv/pip packages is ignored (-I)" 0 env PYTHONPATH="$planted" \
  "$install_poetry" --venv-dir "${work}/venv-pythonpath" --requirements "$req_good"
assert_absent "PYTHONPATH planted modules were not executed" "$planted_marker"
assert_present "PYTHONPATH test: poetry installed" "${work}/venv-pythonpath/bin/poetry"
# Static checks of the other layers (a "-I" or the directory change alone is hidden by the other layer
# in a behavioural test, so removing only one of them must still fail here).
code_lines="$(grep -vE '^[[:space:]]*#' "$install_poetry")"
py_calls="$(grep -E '(^|[[:space:]"/])(python3?|python[0-9.]+)("|[[:space:]])' <<<"$code_lines" | grep -E -- '-m (venv|pip)' || true)"
py_call_count="$(grep -c . <<<"$py_calls" || true)"
py_without_i="$(grep -vE -- '(^|[[:space:]])-I([[:space:]]|$)' <<<"$py_calls" || true)"
if [[ "$py_call_count" -ge 2 && -z "$py_without_i" ]]; then
  echo "  ok   every python invocation (${py_call_count}) runs with -I"
else
  echo "  FAIL python invocations without -I (of ${py_call_count}): ${py_without_i}"
  failures=$((failures + 1))
fi
# shellcheck disable=SC2016
cd_line="$(grep -nE '^[[:space:]]*cd -- "\$clean_dir"[[:space:]]*$' "$install_poetry" | head -n 1 | cut -d: -f1 || true)"
first_py_line="$(grep -nE -- '-m (venv|pip)' "$install_poetry" | grep -vE '^[0-9]+:[[:space:]]*#' | head -n 1 | cut -d: -f1 || true)"
if [[ -n "$cd_line" && -n "$first_py_line" && "$cd_line" -lt "$first_py_line" ]]; then
  echo "  ok   cd -- \"\$clean_dir\" (line ${cd_line}) precedes the first python call (line ${first_py_line})"
else
  echo "  FAIL no 'cd -- \"\$clean_dir\"' before the first python call (cd: '${cd_line}', python: '${first_py_line}')"
  failures=$((failures + 1))
fi
if grep -qE '^[[:space:]]*clean_dir="\$\(mktemp -d\)"' "$install_poetry"; then
  echo "  ok   the clean directory is a fresh mktemp -d"
else
  echo "  FAIL the clean directory is not created with mktemp -d"
  failures=$((failures + 1))
fi
if grep -qE -- 'python3 -I -m venv --clear ' "$install_poetry"; then
  echo "  ok   the virtualenv is created with --clear"
else
  echo "  FAIL the virtualenv is not created with --clear"
  failures=$((failures + 1))
fi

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
echo "All install-poetry tests passed."
