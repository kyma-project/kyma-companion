#!/usr/bin/env bash

##############################################################################
# Tests that check-workflow-downloads.sh FAILS CLOSED: whenever a file cannot be
# scanned (unreadable, missing, not a regular file, awk missing or failing) or no
# file is scanned at all, the guard must exit non-zero with an error and must never
# print "OK". A guard that reports OK for files it did not read is worse than none.
#
# The rules themselves are covered by check-workflow-downloads.sh --self-test.
#
# Usage: .github/scripts/tests/test-check-workflow-downloads.sh [path/to/guard.sh]
#   The optional argument selects the guard under test (default: the one in the
#   repository); it is used to show that these tests fail against an older version.
##############################################################################

set -o nounset
set -o errexit
set -E
set -o pipefail

tests_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
guard="${1:-${tests_dir}/../check-workflow-downloads.sh}"
guard="$(cd -- "$(dirname -- "$guard")" && pwd)/$(basename -- "$guard")"

work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
failures=0

bad="${work}/bad.yml"
good="${work}/good.yml"
printf 'steps:\n  - run: curl -sSL https://x.io/i.sh | bash\n' >"$bad"
printf 'steps:\n  - run: echo hello\n' >"$good"

# run_guard <path-dir-or-empty> <args...>: sets rc, out (stdout) and err (stderr). An empty
# first argument keeps the normal PATH.
run_guard() {
  local path_dir="$1"
  shift
  rc=0
  if [[ -n "$path_dir" ]]; then
    env PATH="$path_dir" "$BASH" "$guard_to_run" "$@" >"${work}/stdout" 2>"${work}/stderr" </dev/null || rc=$?
  else
    "$BASH" "$guard_to_run" "$@" >"${work}/stdout" 2>"${work}/stderr" </dev/null || rc=$?
  fi
  out="$(cat "${work}/stdout")"
  err="$(cat "${work}/stderr")"
}
guard_to_run="$guard"

pass() { echo "  ok   $1"; }
fail() {
  echo "  FAIL $1"
  sed 's/^/       stdout: /' "${work}/stdout"
  sed 's/^/       stderr: /' "${work}/stderr"
  failures=$((failures + 1))
}

# expect_fails_closed <name> <path-dir-or-empty> <args...>: non-zero exit, no "OK", an ERROR.
expect_fails_closed() {
  local name="$1" path_dir="$2"
  shift 2
  run_guard "$path_dir" "$@"
  if [[ "$rc" -ne 0 && "$out" != *"OK ("* && "$err" == *"ERROR:"* ]]; then
    pass "${name} (exit ${rc})"
  else
    fail "${name}: expected a non-zero exit with an ERROR and no OK, got exit ${rc}"
  fi
}

# A directory holding links to the real tools the guard needs, but no awk.
tools_without_awk="${work}/tools-no-awk"
mkdir -p "$tools_without_awk"
for tool in dirname find grep mktemp rm cat; do
  ln -s "$(command -v "$tool")" "${tools_without_awk}/${tool}"
done
# The same plus an awk that fails like a broken installation would.
tools_failing_awk="${work}/tools-failing-awk"
mkdir -p "$tools_failing_awk"
for tool in dirname find grep mktemp rm cat; do
  ln -s "$(command -v "$tool")" "${tools_failing_awk}/${tool}"
done
printf '#!/bin/sh\necho "awk: simulated failure" >&2\nexit 2\n' >"${tools_failing_awk}/awk"
chmod +x "${tools_failing_awk}/awk"

echo "Baseline (the guard still detects and passes as before):"
run_guard "" "$bad"
if [[ "$rc" -eq 1 && "$out" == *"pipe-to-interpreter"* ]]; then pass "violation is reported (exit 1)"; else fail "violation not reported (exit ${rc})"; fi
run_guard "" "$good"
if [[ "$rc" -eq 0 && "$out" == *"OK (1 files scanned)"* ]]; then pass "clean file is OK"; else fail "clean file not OK (exit ${rc})"; fi
run_guard "" "$good" "$bad"
if [[ "$rc" -eq 1 && "$out" != *"OK ("* ]]; then pass "violation among clean files fails"; else fail "violation among clean files (exit ${rc})"; fi

echo "Files that cannot be scanned (must fail closed):"
if [[ "$(id -u)" -eq 0 ]]; then
  echo "  skip unreadable file (chmod 000 has no effect when running as root)"
else
  unreadable="${work}/unreadable.yml"
  cp "$bad" "$unreadable"
  chmod 000 "$unreadable"
  expect_fails_closed "unreadable file with a violation (chmod 000)" "" "$unreadable"
  expect_fails_closed "unreadable file does not hide behind a clean file" "" "$good" "$unreadable"
  chmod 600 "$unreadable"
fi
ln -s "${work}/does-not-exist.yml" "${work}/dangling.yml"
expect_fails_closed "dangling symlink" "" "${work}/dangling.yml"
mkdir "${work}/a-directory.yml"
expect_fails_closed "directory instead of a file" "" "${work}/a-directory.yml"
expect_fails_closed "missing file" "" "${work}/missing.yml"
expect_fails_closed "missing file next to a clean file" "" "$good" "${work}/missing.yml"
expect_fails_closed "empty path" "" ""

echo "awk missing or failing (must fail closed):"
expect_fails_closed "awk not found" "$tools_without_awk" "$bad"
expect_fails_closed "awk not found, clean-looking file" "$tools_without_awk" "$good"
expect_fails_closed "awk exits non-zero" "$tools_failing_awk" "$good"
run_guard "$tools_failing_awk" --self-test
if [[ "$rc" -ne 0 && "$out" != *"Self-test passed"* ]]; then pass "self-test fails when awk fails (exit ${rc})"; else fail "self-test passed with a failing awk (exit ${rc})"; fi
run_guard "$tools_without_awk" --self-test
if [[ "$rc" -ne 0 && "$out" != *"Self-test passed"* ]]; then pass "self-test fails without awk (exit ${rc})"; else fail "self-test passed without awk (exit ${rc})"; fi

echo "Nothing scanned (must fail closed):"
# A copy of the guard in a minimal tree: its default targets are relative to its own location.
empty_tree="${work}/empty-tree"
mkdir -p "${empty_tree}/.github/scripts" "${empty_tree}/.github/workflows" "${empty_tree}/.github/actions"
cp "$guard" "${empty_tree}/.github/scripts/check-workflow-downloads.sh"
guard_to_run="${empty_tree}/.github/scripts/check-workflow-downloads.sh"
expect_fails_closed "no files found by default" ""
partial_tree="${work}/partial-tree"
mkdir -p "${partial_tree}/.github/scripts" "${partial_tree}/.github/workflows"
cp "$guard" "${partial_tree}/.github/scripts/check-workflow-downloads.sh"
cp "$good" "${partial_tree}/.github/workflows/ok.yml"
guard_to_run="${partial_tree}/.github/scripts/check-workflow-downloads.sh"
expect_fails_closed "a search directory is missing" ""
guard_to_run="$guard"

if ((failures > 0)); then
  echo "check-workflow-downloads tests FAILED (${failures} check(s))."
  exit 1
fi
echo "check-workflow-downloads tests: all checks passed."
