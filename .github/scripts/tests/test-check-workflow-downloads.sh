#!/usr/bin/env bash

##############################################################################
# Tests that check-workflow-downloads.sh FAILS CLOSED: whenever a file cannot be
# scanned (unreadable, missing, not a regular file, awk missing or failing) or no
# file is scanned at all, the guard must exit non-zero with an error and must never
# print "OK". A guard that reports OK for files it did not read is worse than none.
#
# It also tests WHAT the default scan covers (workflows .yml and .yaml, composite actions of any
# file type, symlinks, every file under .github/scripts, a copy of the guard in a subdirectory, a
# repository below a "tests" directory, scripts in .github/scripts/tests/, and the exact-path exclusion
# of the guard and of the two test scripts that hold the patterns as fixture text; test-install-helm-chart.sh is scanned and carries per-line markers), the exact-path exemption of install-helm-chart.sh for the helm rules,
# files named like "a=b.yml", bare carriage returns, and a temp-dir-free self-test.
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
for tool in dirname find grep mktemp rm cat tail; do
  ln -s "$(command -v "$tool")" "${tools_without_awk}/${tool}"
done
# The same plus an awk that fails like a broken installation would.
tools_failing_awk="${work}/tools-failing-awk"
mkdir -p "$tools_failing_awk"
for tool in dirname find grep mktemp rm cat tail; do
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


# ---------------------------------------------------------------------------------------------
# Scope of the default scan, tested on temporary repository trees with a copy of the guard.
# ---------------------------------------------------------------------------------------------
bad_line='      - run: curl -sSL https://example.com/i.sh | bash'
clean_workflow=$'on: push\njobs:\n  j:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo hello\n'

# make_tree <dir>: a clean repository with the guard copied to <dir>/.github/scripts/.
make_tree() {
  local d="$1"
  mkdir -p "${d}/.github/workflows" "${d}/.github/actions/x" "${d}/.github/scripts/tests"
  cp "$guard" "${d}/.github/scripts/check-workflow-downloads.sh"
  printf '%s' "$clean_workflow" >"${d}/.github/workflows/ok.yaml"
  printf '%s' "$clean_workflow" >"${d}/.github/workflows/ok.yml"
  printf 'name: x\nruns:\n  using: composite\n  steps: []\n' >"${d}/.github/actions/x/action.yml"
  printf '#!/usr/bin/env bash\necho hello\n' >"${d}/.github/scripts/ok.sh"
  # A test script that contains the patterns as fixture text on purpose: excluded by its exact path
  # (the other files of the tests directory are scanned).
  printf '%s\n' "$bad_line" >"${d}/.github/scripts/tests/test-check-workflow-downloads.sh"
}
# tree_guard <dir> [args...]: runs the tree's own guard copy from an unrelated directory.
tree_guard() {
  local d="$1"
  shift
  rc=0
  (cd "$work" && "$BASH" "${d}/.github/scripts/check-workflow-downloads.sh" "$@") >"${work}/stdout" 2>"${work}/stderr" </dev/null || rc=$?
  out="$(cat "${work}/stdout")"
  err="$(cat "${work}/stderr")"
}
# expect_tree_flags <name> <dir> <relative path of the planted file>
expect_tree_flags() {
  tree_guard "$2"
  if [[ "$rc" -eq 1 && "$out" == *"$3:"*"[pipe-to-interpreter]"* && "$out" != *"OK ("* ]]; then
    pass "${1} is scanned and flagged"
  else
    fail "${1}: expected exit 1 and a pipe-to-interpreter finding in ${3}, got exit ${rc}"
  fi
}
# expect_tree_ok <name> <dir>
expect_tree_ok() {
  tree_guard "$2"
  if [[ "$rc" -eq 0 && "$out" == *"OK ("* ]]; then pass "$1"; else fail "${1}: expected OK, got exit ${rc}"; fi
}

echo "Default scan scope (a bad pattern planted in each location must be flagged):"
trees="${work}/trees"
mkdir -p "$trees"
make_tree "${trees}/clean"
expect_tree_ok "clean tree passes (a fixture-text test script with a planted pattern is excluded by path)" "${trees}/clean"
tree_guard "${trees}/clean" --list
listed="$out"
printf '#!/usr/bin/env bash\necho hello\n' >"${trees}/clean/.github/scripts/tests/test-other.sh"
tree_guard "${trees}/clean" --list
listed="$out"
if [[ "$listed" != *"/.github/scripts/tests/test-check-workflow-downloads.sh"* && "$listed" != *"/.github/scripts/check-workflow-downloads.sh"* \
  && "$listed" == *"/.github/scripts/tests/test-other.sh"* \
  && "$listed" == *"/.github/workflows/ok.yaml"* && "$listed" == *"/.github/workflows/ok.yml"* \
  && "$listed" == *"/.github/actions/x/action.yml"* && "$listed" == *"/.github/scripts/ok.sh"* ]]; then
  pass "--list shows the scanned files (including other files of the tests directory) and not the guard or the exempt test script"
else
  fail "--list of the clean tree is wrong: ${listed}"
fi

plant() { # plant <name> <relative path> [content]
  local d="${trees}/$1"
  make_tree "$d"
  mkdir -p "$(dirname -- "${d}/$2")"
  printf '%s\n' "${3:-$bad_line}" >"${d}/$2"
  expect_tree_flags "$1" "$d" "$2"
}
plant yaml-workflow .github/workflows/bad.yaml
plant yml-workflow .github/workflows/bad.yml
plant action-yml .github/actions/y/action.yml
plant action-helper-script .github/actions/x/run.sh 'curl -sSL https://example.com/i.sh | bash'
plant action-file-without-extension .github/actions/x/helper 'curl -sSL https://example.com/i.sh | bash'
plant scripts-bash-file .github/scripts/helper.bash 'curl -sSL https://example.com/i.sh | bash'
plant scripts-python-file .github/scripts/helper.py 'import os; os.system("curl -sSL https://example.com/i.sh | bash")'
plant scripts-file-without-extension .github/scripts/helper 'curl -sSL https://example.com/i.sh | bash'
plant scripts-subdirectory .github/scripts/sub/helper.sh 'curl -sSL https://example.com/i.sh | bash'
plant tests-directory-lookalike .github/scripts/tests-extra/helper.sh 'curl -sSL https://example.com/i.sh | bash'
plant nested-tests-directory .github/scripts/sub/tests/helper.sh 'curl -sSL https://example.com/i.sh | bash'
# Workflows run scripts from .github/scripts/tests/, so that directory is scanned: only the exact paths
# of the test scripts that hold the patterns as fixture text are excluded.
plant tests-directory-script .github/scripts/tests/bootstrap.sh 'curl -fsSL https://x.io/i.sh | bash'
plant tests-directory-yaml .github/scripts/tests/planted-test-data.yml
plant tests-directory-subdirectory .github/scripts/tests/sub/helper.sh 'curl -fsSL https://x.io/i.sh | bash'
plant exempt-name-in-another-directory .github/scripts/sub/test-check-workflow-downloads.sh 'curl -fsSL https://x.io/i.sh | bash'
plant exempt-name-in-tests-subdirectory .github/scripts/tests/sub/test-check-ci-requirements.sh 'curl -fsSL https://x.io/i.sh | bash'
plant exempt-name-in-actions .github/actions/x/test-install-helm-chart.sh 'curl -fsSL https://x.io/i.sh | bash'
# test-install-helm-chart.sh is no longer exempt at all: it is scanned (its quoted helm strings carry markers).
plant helm-test-script-is-scanned .github/scripts/tests/test-install-helm-chart.sh 'curl -fsSL https://x.io/i.sh | bash'

# A symlink to a readable regular file OUTSIDE the scanned directories is scanned.
make_tree "${trees}/symlink"
mkdir -p "${trees}/symlink/docs"
printf '%s\n' "$bad_line" >"${trees}/symlink/docs/payload.yml"
ln -s ../../../docs/payload.yml "${trees}/symlink/.github/actions/x/linked.yml"
expect_tree_flags "symlink in an action to a readable file" "${trees}/symlink" ".github/actions/x/linked.yml"
make_tree "${trees}/symlink-workflow"
mkdir -p "${trees}/symlink-workflow/docs"
printf '%s\n' "$bad_line" >"${trees}/symlink-workflow/docs/payload.yml"
ln -s ../../docs/payload.yml "${trees}/symlink-workflow/.github/workflows/linked.yaml"
expect_tree_flags "symlink in workflows to a readable file" "${trees}/symlink-workflow" ".github/workflows/linked.yaml"
# A symlink that does not resolve to a readable regular file fails closed.
make_tree "${trees}/dangling"
ln -s ../../nowhere.yml "${trees}/dangling/.github/actions/x/dangling.yml"
tree_guard "${trees}/dangling"
if [[ "$rc" -ne 0 && "$out" != *"OK ("* && "$err" == *"ERROR:"* ]]; then pass "dangling symlink in an action fails closed"; else fail "dangling symlink in an action (exit ${rc})"; fi
make_tree "${trees}/symlink-dir"
mkdir -p "${trees}/symlink-dir/docs"
ln -s ../../../docs "${trees}/symlink-dir/.github/actions/x/dir-link"
tree_guard "${trees}/symlink-dir"
if [[ "$rc" -ne 0 && "$out" != *"OK ("* && "$err" == *"ERROR:"* ]]; then pass "symlink to a directory fails closed"; else fail "symlink to a directory (exit ${rc})"; fi
make_tree "${trees}/symlink-workflow-dir"
mkdir -p "${trees}/symlink-workflow-dir/docs"
ln -s ../../docs "${trees}/symlink-workflow-dir/.github/workflows/dir-link.yml"
tree_guard "${trees}/symlink-workflow-dir"
if [[ "$rc" -ne 0 && "$out" != *"OK ("* && "$err" == *"ERROR:"* ]]; then pass "workflow symlink to a directory fails closed"; else fail "workflow symlink to a directory (exit ${rc})"; fi

# A copy of the guard in a subdirectory is scanned (only the exact guard path is excluded). The copy
# holds the patterns as its own test data, so it must be flagged.
make_tree "${trees}/guard-copy"
mkdir -p "${trees}/guard-copy/.github/scripts/sub"
cp "$guard" "${trees}/guard-copy/.github/scripts/sub/check-workflow-downloads.sh"
tree_guard "${trees}/guard-copy"
if [[ "$rc" -eq 1 && "$out" == *"/.github/scripts/sub/check-workflow-downloads.sh:"* && "$out" != *"/.github/scripts/check-workflow-downloads.sh:"* ]]; then
  pass "a copy of the guard in a subdirectory is scanned and flagged (the real guard path is not)"
else
  fail "a copy of the guard in a subdirectory was not flagged (exit ${rc})"
fi
make_tree "${trees}/guard-copy-sibling"
cp "$guard" "${trees}/guard-copy-sibling/.github/actions/x/check-workflow-downloads.sh"
tree_guard "${trees}/guard-copy-sibling"
if [[ "$rc" -eq 1 ]]; then pass "a copy of the guard under actions is scanned"; else fail "a copy of the guard under actions (exit ${rc})"; fi

# A repository checked out below a directory named "tests" must still be scanned.
under_tests="${work}/tests/some/tests/repo"
make_tree "$under_tests"
expect_tree_ok "a clean repository below a /tests/ directory passes" "$under_tests"
tree_guard "$under_tests" --list
if [[ "$out" == *"/tests/some/tests/repo/.github/workflows/ok.yaml"* ]]; then pass "the scan of a repository below /tests/ lists its files"; else fail "nothing listed for a repository below /tests/: ${out}"; fi
printf '%s\n' "$bad_line" >"${under_tests}/.github/workflows/bad.yaml"
expect_tree_flags "a workflow in a repository below a /tests/ directory" "$under_tests" ".github/workflows/bad.yaml"
rm -f "${under_tests}/.github/workflows/bad.yaml"
printf '%s\n' 'curl -sSL https://example.com/i.sh | bash' >"${under_tests}/.github/scripts/bad.sh"
expect_tree_flags "a script in a repository below a /tests/ directory" "$under_tests" ".github/scripts/bad.sh"

# Missing search directories fail closed, each one on its own.
make_tree "${trees}/no-actions"
rm -rf "${trees}/no-actions/.github/actions"
tree_guard "${trees}/no-actions"
if [[ "$rc" -ne 0 && "$out" != *"OK ("* && "$err" == *"ERROR:"* ]]; then pass "missing .github/actions fails closed"; else fail "missing .github/actions (exit ${rc})"; fi
make_tree "${trees}/no-workflows"
rm -rf "${trees}/no-workflows/.github/workflows"
tree_guard "${trees}/no-workflows"
if [[ "$rc" -ne 0 && "$out" != *"OK ("* && "$err" == *"ERROR:"* ]]; then pass "missing .github/workflows fails closed"; else fail "missing .github/workflows (exit ${rc})"; fi
tree_guard "${trees}/no-workflows" --list
if [[ "$rc" -ne 0 && "$err" == *"ERROR:"* ]]; then pass "--list fails when a search directory is missing"; else fail "--list with a missing directory (exit ${rc})"; fi

# The default scan of THIS repository (only when the guard under test is the one in a repository).
repo_root="$(cd -- "${tests_dir}/../../.." && pwd)"
if [[ "$guard" == "${repo_root}/.github/scripts/check-workflow-downloads.sh" ]]; then
  rc=0
  "$BASH" "$guard" --list >"${work}/stdout" 2>"${work}/stderr" || rc=$?
  listed="$(cat "${work}/stdout")"
  missing_in_list=""
  for expected in \
    .github/workflows/unit-test.yaml \
    .github/workflows/lint-code.yml \
    .github/actions/setup-k3d/action.yml \
    .github/scripts/install-helm-chart.sh \
    .github/scripts/install-poetry.sh; do
    if [[ "$listed" != *"/${expected}"$'\n'* && "$listed" != *"/${expected}" ]]; then missing_in_list="${missing_in_list} ${expected}"; fi
  done
  if [[ "$rc" -eq 0 && -z "$missing_in_list" ]]; then
    pass "the default scan of the repository lists a .yaml workflow, a .yml workflow, an action.yml and the helm installer"
  else
    fail "the default scan of the repository does not list:${missing_in_list} (exit ${rc})"
  fi
  if [[ "$listed" != *"/.github/scripts/check-workflow-downloads.sh"* \
    && "$listed" != *"/.github/scripts/tests/test-check-workflow-downloads.sh"* \
    && "$listed" != *"/.github/scripts/tests/test-check-ci-requirements.sh"* ]]; then
    pass "the default scan of the repository excludes the guard and the two fixture-text test scripts"
  else
    fail "the default scan of the repository lists the guard or a fixture-text test script"
  fi
  # Every other script that a workflow runs from the tests directory is scanned.
  missing_tests=""
  for t in test-download-verified.sh test-installers.sh test-install-uv.sh test-install-helm-chart.sh; do
    if [[ "$listed" != *"/.github/scripts/tests/${t}"* ]]; then missing_tests="${missing_tests} ${t}"; fi
  done
  if [[ -z "$missing_tests" ]]; then pass "the default scan of the repository lists the other test scripts"; else fail "the default scan does not list:${missing_tests}"; fi
  listed_count="$(grep -c . <<<"$listed")"
  yaml_count="$(grep -cE '\.ya?ml$' <<<"$listed" || true)"
  if [[ "$listed_count" -ge 40 && "$yaml_count" -ge 30 ]]; then pass "the default scan covers ${listed_count} files (${yaml_count} YAML)"; else fail "the default scan is suspiciously small: ${listed_count} files, ${yaml_count} YAML"; fi
fi

echo "Helm exemption (exact path of install-helm-chart.sh only):"
# shellcheck disable=SC2016
helm_install_line='helm install "$release" "${work_dir}/redis-stack-0.4.21.tgz" --namespace "$namespace"'
make_tree "${trees}/helm-ok"
printf '#!/usr/bin/env bash\n%s\n' "$helm_install_line" >"${trees}/helm-ok/.github/scripts/install-helm-chart.sh"
expect_tree_ok "helm install in .github/scripts/install-helm-chart.sh is allowed" "${trees}/helm-ok"
tree_guard "${trees}/helm-ok" "${trees}/helm-ok/.github/scripts/install-helm-chart.sh"
if [[ "$rc" -eq 0 ]]; then pass "the exemption also applies to the file given by path"; else fail "exempt file given by path (exit ${rc})"; fi
(cd "${trees}/helm-ok/.github/scripts" && tree_guard "${trees}/helm-ok" ./install-helm-chart.sh)
if [[ "$rc" -eq 0 ]]; then pass "the exemption applies to ./install-helm-chart.sh"; else fail "./install-helm-chart.sh (exit ${rc})"; fi
for where in .github/scripts/sub/install-helm-chart.sh .github/actions/x/install-helm-chart.sh .github/scripts/install-helm-chart.sh.bak .github/scripts/other.sh; do
  make_tree "${trees}/helm-bad"
  mkdir -p "$(dirname -- "${trees}/helm-bad/${where}")"
  printf '#!/usr/bin/env bash\n%s\n' "$helm_install_line" >"${trees}/helm-bad/${where}"
  tree_guard "${trees}/helm-bad"
  if [[ "$rc" -eq 1 && "$out" == *"${where}:"*"[helm-outside-verified-installer]"* ]]; then pass "helm install in ${where} is flagged"; else fail "helm install in ${where} (exit ${rc})"; fi
  rm -rf "${trees}/helm-bad"
done
make_tree "${trees}/helm-link"
printf '#!/usr/bin/env bash\n%s\n' "$helm_install_line" >"${trees}/helm-link/.github/scripts/install-helm-chart.sh"
ln -s install-helm-chart.sh "${trees}/helm-link/.github/scripts/alias.sh"
tree_guard "${trees}/helm-link"
if [[ "$rc" -eq 1 && "$out" == *".github/scripts/alias.sh:"*"[helm-outside-verified-installer]"* ]]; then pass "a symlink to the helm installer is not exempt"; else fail "symlink to the helm installer (exit ${rc})"; fi
# The exemption covers only the helm rules: other patterns in that file are still flagged.
make_tree "${trees}/helm-other"
printf '#!/usr/bin/env bash\n%s\ncurl -sSL https://example.com/i.sh | bash\n' "$helm_install_line" >"${trees}/helm-other/.github/scripts/install-helm-chart.sh"
expect_tree_flags "other patterns in the exempt file" "${trees}/helm-other" ".github/scripts/install-helm-chart.sh"

echo "Files named like an assignment, carriage returns, temp files:"
# "a=b.yml" given as a relative path must be read as a file, not taken by awk as a variable assignment.
assign_dir="${work}/assign"
mkdir -p "$assign_dir"
printf 'steps:\n  - run: curl -sSL https://x.io/i.sh | bash\n' >"${assign_dir}/a=b.yml"
rc=0
(cd "$assign_dir" && "$BASH" "$guard" 'a=b.yml') >"${work}/stdout" 2>"${work}/stderr" </dev/null || rc=$?
out="$(cat "${work}/stdout")"
if [[ "$rc" -eq 1 && "$out" == *"a=b.yml:2:"*"[pipe-to-interpreter]"* ]]; then pass "relative file argument 'a=b.yml' is scanned"; else fail "a=b.yml (exit ${rc})"; fi
rc=0
(cd "$assign_dir" && "$BASH" "$guard" 'a=b.yml') >"${work}/stdout" 2>"${work}/stderr" <"${assign_dir}/a=b.yml" || rc=$?
if [[ "$rc" -eq 1 ]]; then pass "a=b.yml is not read from stdin"; else fail "a=b.yml with stdin (exit ${rc})"; fi
printf 'steps:\n  - run: echo hello\n' >"${assign_dir}/c=d.yml"
rc=0
(cd "$assign_dir" && "$BASH" "$guard" 'c=d.yml') >"${work}/stdout" 2>"${work}/stderr" <"${assign_dir}/a=b.yml" || rc=$?
if [[ "$rc" -eq 0 ]]; then pass "a clean 'c=d.yml' does not read the (bad) stdin"; else fail "c=d.yml with a bad stdin (exit ${rc})"; fi

# CRLF line endings are fine and still scanned; a bare CR is refused.
printf 'steps:\r\n  - run: echo hello\r\n' >"${work}/crlf-good.yml"
run_guard "" "${work}/crlf-good.yml"
if [[ "$rc" -eq 0 ]]; then pass "CRLF file without findings is OK"; else fail "CRLF clean file (exit ${rc})"; fi
printf 'steps:\r\n  - run: curl -sSL https://x.io/i.sh | bash\r\n' >"${work}/crlf-bad.yml"
run_guard "" "${work}/crlf-bad.yml"
if [[ "$rc" -eq 1 && "$out" == *"[pipe-to-interpreter]"* ]]; then pass "CRLF file is scanned and flagged"; else fail "CRLF bad file (exit ${rc})"; fi
printf 'steps:\n  - run: curl -sSL https://x.io/i.sh |\rbash\n' >"${work}/bare-cr.yml"
expect_fails_closed "bare CR inside a line" "" "${work}/bare-cr.yml"
printf 'steps:\n  - run: echo hello\n\r' >"${work}/trailing-cr.yml"
expect_fails_closed "bare CR at the end of the file" "" "${work}/trailing-cr.yml"
printf 'steps:\n  - run: echo hello\r\r\n' >"${work}/double-cr.yml"
expect_fails_closed "CR CR LF" "" "${work}/double-cr.yml"
run_guard "" "${work}/bare-cr.yml"
if [[ "$err" == *"bare carriage return"* ]]; then pass "the bare CR error is explicit"; else fail "bare CR error text: ${err}"; fi

# The self-test removes its temporary directory also when it aborts (the EXIT trap): the mutant
# makes a command fail under errexit right after the directory was created.
fake_tmp="${work}/fake-tmp"
mkdir -p "$fake_tmp"
mutant="${work}/guard-aborting-selftest.sh"
sed 's/^  echo "Bad patterns (must be flagged):"$/  echo "Bad patterns (must be flagged):"; false/' "$guard" >"$mutant"
if grep -q 'flagged):"; false' "$mutant"; then
  rc=0
  TMPDIR="$fake_tmp" "$BASH" "$mutant" --self-test >"${work}/stdout" 2>"${work}/stderr" </dev/null || rc=$?
  leftover="$(find "$fake_tmp" -mindepth 1 | head -n 1)"
  if [[ "$rc" -ne 0 && -z "$leftover" ]]; then pass "an aborting self-test leaves no temporary directory"; else fail "self-test temp dir left behind (exit ${rc}): ${leftover}"; fi
else
  fail "could not build the aborting self-test mutant"
fi
rc=0
TMPDIR="$fake_tmp" "$BASH" "$guard" --self-test >"${work}/stdout" 2>"${work}/stderr" </dev/null || rc=$?
leftover="$(find "$fake_tmp" -mindepth 1 | head -n 1)"
if [[ "$rc" -eq 0 && -z "$leftover" ]]; then pass "a passing self-test leaves no temporary directory"; else fail "passing self-test temp dir (exit ${rc}): ${leftover}"; fi

if ((failures > 0)); then
  echo "check-workflow-downloads tests FAILED (${failures} check(s))."
  exit 1
fi
echo "check-workflow-downloads tests: all checks passed."
