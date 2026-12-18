#!/usr/bin/env bash

##############################################################################
# Offline tests for .github/scripts/check-ci-requirements.sh. They run the real lint
# on the real repository (must pass) and on temporary copies of the files it reads
# with ONE deliberate defect each (must fail with the expected finding), for example:
# a flag dropped from a pip install line, an unhashed or malformed requirement, an
# index/-e/URL line, and .in/.txt pins that differ.
#
# Usage: .github/scripts/tests/test-check-ci-requirements.sh [path/to/check-ci-requirements.sh]
#   The optional argument selects the lint under test (default: the repository's).
##############################################################################

# The fixtures below are literal text on purpose: nothing in them may expand.
# shellcheck disable=SC2016
set -o nounset
set -o errexit
set -E
set -o pipefail

tests_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd -- "${tests_dir}/../../.." && pwd)"
lint="${1:-${tests_dir}/../check-ci-requirements.sh}"
lint="$(cd -- "$(dirname -- "$lint")" && pwd)/$(basename -- "$lint")"

work="$(mktemp -d)"
trap 'rm -rf -- "${work:?}"' EXIT
failures=0
n=0

pass() { echo "  ok   $1"; }
fail() {
  echo "  FAIL $1"
  sed 's/^/       /' "${work}/stderr" "${work}/stdout" 2>/dev/null || true
  failures=$((failures + 1))
}

wait_in="scripts/python/wait-for-commit-check/requirements.in"
wait_txt="scripts/python/wait-for-commit-check/requirements.txt"
zeros64="$(printf '0%.0s' $(seq 1 64))"
zeros63="$(printf '0%.0s' $(seq 1 63))"
upper64="$(printf 'A%.0s' $(seq 1 64))"

# fresh_tree <name>: a copy of everything the lint reads.
fresh_tree() {
  local d="${work}/tree-$1"
  rm -rf "${d:?}"
  mkdir -p "${d}/.github/workflows" "${d}/.github/scripts" "${d}/scripts/python/wait-for-commit-check"
  cp "${repo_root}/${wait_in}" "${repo_root}/${wait_txt}" "${d}/scripts/python/wait-for-commit-check/"
  cat >"${d}/.github/workflows/good.yaml" <<'YAML'
jobs:
  j:
    steps:
      # pip install -r mentioned in a comment is ignored
      - run: pip install --require-hashes --only-binary=:all: -r scripts/python/wait-for-commit-check/requirements.txt
      - run: |
          python -m pip install \
            --require-hashes \
            --only-binary=:all: \
            -r requirements.txt
      - run: >
          pip install
          --require-hashes --only-binary=:all:
          -r requirements.txt
      - run: pip install requests==2.32.4
YAML
  printf '#!/usr/bin/env bash\npython -I -m pip install --require-hashes --only-binary=:all: -r "$1"\n' >"${d}/.github/scripts/ok.sh"
  echo "$d"
}

# run_lint <tree> [args]: sets rc, out, err.
run_lint() {
  local d="$1"
  shift
  rc=0
  "$BASH" "$lint" --root "$d" "$@" >"${work}/stdout" 2>"${work}/stderr" </dev/null || rc=$?
  out="$(cat "${work}/stdout")"
  err="$(cat "${work}/stderr")"
}
# expect_ok <name> <tree>
expect_ok() {
  n=$((n + 1))
  run_lint "$2"
  if [[ "$rc" -eq 0 && "$out" == *"OK ("* ]]; then pass "$1"; else fail "${1}: expected OK, got exit ${rc}"; fi
}
# expect_finding <name> <tree> <expected exit> <text in the output>
expect_finding() {
  n=$((n + 1))
  run_lint "$2"
  if [[ "$rc" -eq "$3" && "$err" == *"$4"* && "$out" != *"OK ("* ]]; then pass "$1"; else fail "${1}: expected exit ${3} and '${4}', got exit ${rc}"; fi
}
# mutate <tree> <relative file> <python-expression on s>
mutate() {
  python3 -I - "$1/$2" "$3" <<'PY'
import sys
p, expr = sys.argv[1], sys.argv[2]
s = open(p).read()
before = s
s = eval(expr, {"s": s})
if s == before:
    sys.exit("mutation did not change " + p + ": " + expr)
open(p, "w").write(s)
PY
}

echo "check-ci-requirements.sh on the repository:"
n=$((n + 1))
rc=0
"$BASH" "$lint" >"${work}/stdout" 2>"${work}/stderr" </dev/null || rc=$?
if [[ "$rc" -eq 0 && "$(cat "${work}/stdout")" == *"OK ("* ]]; then pass "the repository passes"; else fail "the repository does not pass (exit ${rc})"; fi

echo "Positive control and pip install -r flags:"
t="$(fresh_tree base)"
expect_ok "a consistent tree passes (comments, backslashes and folded scalars handled)" "$t"

t="$(fresh_tree pip1)"
mutate "$t" .github/workflows/good.yaml 's.replace("pip install --require-hashes --only-binary=:all: -r scripts", "pip install --only-binary=:all: -r scripts")'
expect_finding "a workflow line without --require-hashes is flagged" "$t" 1 "without --require-hashes"
t="$(fresh_tree pip2)"
mutate "$t" .github/workflows/good.yaml 's.replace("pip install --require-hashes --only-binary=:all: -r scripts", "pip install --require-hashes -r scripts")'
expect_finding "a workflow line without --only-binary=:all: is flagged" "$t" 1 "without --only-binary"
t="$(fresh_tree pip3)"
mutate "$t" .github/workflows/good.yaml 's.replace("            --only-binary=:all: \\\n", "")'
expect_finding "a backslash-continued command without --only-binary is flagged" "$t" 1 "without --only-binary"
t="$(fresh_tree pip4)"
mutate "$t" .github/workflows/good.yaml 's.replace("          --require-hashes --only-binary=:all:\n", "")'
expect_finding "a folded-scalar command without the flags is flagged" "$t" 1 "requirements-file install without"
t="$(fresh_tree pip5)"
printf 'steps:\n  - run: python3 -m pip install -r requirements.txt\n' >"${t}/.github/workflows/bad.yml"
expect_finding "-r without any flag is flagged" "$t" 1 "bad.yml"
t="$(fresh_tree pip6)"
printf 'steps:\n  - run: pip install --requirement=requirements.txt --require-hashes\n' >"${t}/.github/workflows/bad.yml"
expect_finding "--requirement= without --only-binary is flagged" "$t" 1 "without --only-binary"
t="$(fresh_tree pip7)"
printf '#!/usr/bin/env bash\npip install -r "$1"\n' >"${t}/.github/scripts/bad.sh"
expect_finding "a CI script without the flags is flagged" "$t" 1 "bad.sh"
t="$(fresh_tree pip8)"
mkdir -p "${t}/.github/actions/x"
printf 'runs:\n  using: composite\n  steps:\n    - shell: bash\n      run: pip install -r requirements.txt --only-binary=:all:\n' >"${t}/.github/actions/x/action.yml"
expect_finding "a composite action without --require-hashes is flagged" "$t" 1 "action.yml"
# The flags must be real, standalone options: not a substring of another argument or value.
t="$(fresh_tree pip-substring)"
printf 'steps:\n  - run: pip install -r other.txt --log=/tmp/--require-hashes--only-binary=:all:\n' >"${t}/.github/workflows/bad.yml"
expect_finding "both flags only inside another option value are flagged" "$t" 1 "without --require-hashes"
t="$(fresh_tree pip-quoted-value)"
printf 'steps:\n  - run: pip install -r req.txt -c "--require-hashes" --only-binary=:all:\n' >"${t}/.github/workflows/bad.yml"
expect_finding "--require-hashes as a quoted option value is flagged" "$t" 1 "without --require-hashes"
t="$(fresh_tree pip-hashes-equals)"
printf 'steps:\n  - run: pip install -r req.txt --require-hashes=0 --only-binary=:all:\n' >"${t}/.github/workflows/bad.yml"
expect_finding "--require-hashes=0 is flagged" "$t" 1 "without --require-hashes"
t="$(fresh_tree pip-only-binary-value)"
printf 'steps:\n  - run: pip install -r req.txt --require-hashes --log=/tmp/--only-binary=:all:\n' >"${t}/.github/workflows/bad.yml"
expect_finding "--only-binary=:all: inside another option value is flagged" "$t" 1 "without --only-binary"
t="$(fresh_tree pip-only-binary-other)"
printf 'steps:\n  - run: pip install -r req.txt --require-hashes --only-binary=:all:x\n' >"${t}/.github/workflows/bad.yml"
expect_finding "--only-binary=:all:x is flagged" "$t" 1 "without --only-binary"
t="$(fresh_tree pip-good-forms)"
printf 'steps:\n  - run: pip install -r req.txt --require-hashes --only-binary :all:\n  - run: pip3 install --only-binary=:all: --requirement=req.txt --require-hashes\n' >"${t}/.github/workflows/ok2.yml"
expect_ok "the flags in any order, with --only-binary :all: and --requirement=, pass" "$t"
# A flag right after an option that consumes a value is that option's VALUE (pip --log takes the next
# word as the log file name, so "--log --require-hashes" leaves hash checking off).
t="$(fresh_tree pip-log-consumes-flag)"
printf 'steps:\n  - run: pip install -r req.txt --log --require-hashes --only-binary=:all:\n' >"${t}/.github/workflows/bad.yml"
expect_finding "--require-hashes consumed as the value of --log is flagged" "$t" 1 "without --require-hashes"
t="$(fresh_tree pip-proxy-consumes-flag)"
printf 'steps:\n  - run: pip install --require-hashes -r req.txt --proxy --only-binary=:all:\n' >"${t}/.github/workflows/bad.yml"
expect_finding "--only-binary=:all: consumed as the value of --proxy is flagged" "$t" 1 "without --only-binary"
t="$(fresh_tree pip-short-constraint-consumes-flag)"
printf 'steps:\n  - run: pip install -c --require-hashes --only-binary=:all: -r req.txt\n' >"${t}/.github/workflows/bad.yml"
expect_finding "--require-hashes consumed as the value of -c is flagged" "$t" 1 "without --require-hashes"
t="$(fresh_tree pip-abbreviated-log-consumes-flag)"
printf 'steps:\n  - run: pip install -r req.txt --lo --require-hashes --only-binary=:all:\n' >"${t}/.github/workflows/bad.yml"
expect_finding "an abbreviated --log still consumes the next word" "$t" 1 "without --require-hashes"
t="$(fresh_tree pip-only-binary-separate-consumed)"
printf 'steps:\n  - run: pip install -r req.txt --require-hashes --only-binary --no-binary :all:\n' >"${t}/.github/workflows/bad.yml"
expect_finding "--only-binary followed by another option is flagged" "$t" 1 "without --only-binary"
# Global options between pip and "install", and other spellings of the command.
t="$(fresh_tree pip-global-isolated)"
printf 'steps:\n  - run: pip --isolated install -r requirements.txt\n' >"${t}/.github/workflows/bad.yml"
expect_finding "pip --isolated install -r without the flags is flagged" "$t" 1 "without --require-hashes"
t="$(fresh_tree pip-global-quiet)"
printf 'steps:\n  - run: python -m pip -q install -r requirements.txt\n' >"${t}/.github/workflows/bad.yml"
expect_finding "python -m pip -q install -r without the flags is flagged" "$t" 1 "without --require-hashes"
t="$(fresh_tree pip-global-cache-dir)"
printf 'steps:\n  - run: python3 -m pip --cache-dir /tmp/c install -r requirements.txt\n' >"${t}/.github/workflows/bad.yml"
expect_finding "a global option with a value before install is handled" "$t" 1 "without --require-hashes"
t="$(fresh_tree pip-mpip)"
printf 'steps:\n  - run: python3 -mpip install -r requirements.txt\n' >"${t}/.github/workflows/bad.yml"
expect_finding "python -mpip install -r is flagged" "$t" 1 "without --require-hashes"
t="$(fresh_tree pip-quoted-path)"
printf '#!/usr/bin/env bash\n"${venv_dir}/bin/pip" install -r "$1"\n' >"${t}/.github/scripts/bad.sh"
expect_finding "a quoted pip path is flagged" "$t" 1 "bad.sh"
t="$(fresh_tree uv-pip)"
printf 'steps:\n  - run: uv pip install -r requirements.txt\n' >"${t}/.github/workflows/bad.yml"
expect_finding "uv pip install -r without the flags is flagged" "$t" 1 "without --require-hashes"
t="$(fresh_tree pip-second-command)"
printf 'steps:\n  - run: pip install wheel && pip install -r requirements.txt\n' >"${t}/.github/workflows/bad.yml"
expect_finding "a second pip command on the same line is checked" "$t" 1 "without --require-hashes"
# Abbreviated and attached spellings of the requirements option.
for spelling in '--requirem requirements.txt' '--req requirements.txt' '--requirem=requirements.txt' '--requirement=requirements.txt' '-rrequirements.txt' '-qr requirements.txt'; do
  t="$(fresh_tree "pip-spelling-${n}")"
  printf 'steps:\n  - run: pip install %s\n' "$spelling" >"${t}/.github/workflows/bad.yml"
  expect_finding "pip install ${spelling} without the flags is flagged" "$t" 1 "without --require-hashes"
done
t="$(fresh_tree pip-good-global-and-values)"
printf 'steps:\n  - run: python -m pip -q --isolated install --log /tmp/l --require-hashes --only-binary=:all: -r req.txt\n  - run: pip --cache-dir /tmp/c install -c c.txt --upgrade --require-hashes --only-binary :all: -rreq.txt\n  - run: uv pip install --require-hashes --only-binary=:all: --requirem req.txt\n' >"${t}/.github/workflows/ok3.yml"
expect_ok "global options, option values before the flags and other requirement spellings pass" "$t"
t="$(fresh_tree pip9)"
mkdir -p "${t}/.github/scripts/tests"
printf 'pip install -r x\n' >"${t}/.github/scripts/tests/bad.sh"
expect_finding "a script in the tests directory is linted (workflows run it)" "$t" 1 "tests/bad.sh"
t="$(fresh_tree pip10)"
mkdir -p "${t}/.github/scripts/tests"
printf 'pip install -r x\n' >"${t}/.github/scripts/tests/test-check-ci-requirements.sh"
expect_ok "only this lint's own test script (fixture text) is not linted" "$t"

echo "Hashed requirements files:"
hashed_files=("$wait_txt")
for rel in "${hashed_files[@]}"; do
  base="$(basename -- "$(dirname -- "$rel")")"
  t="$(fresh_tree "unhashed-${base}")"
  printf 'otherpkg==1.0.0\n' >>"${t}/${rel}"
  expect_finding "${rel}: a requirement without hashes is flagged" "$t" 1 "no --hash=sha256"
  t="$(fresh_tree "editable-${base}")"
  printf -- '-e .\n' >>"${t}/${rel}"
  expect_finding "${rel}: an -e line is flagged" "$t" 1 "option line not allowed"
  t="$(fresh_tree "index-${base}")"
  printf -- '--index-url https://evil.example/simple\n' >>"${t}/${rel}"
  expect_finding "${rel}: an index line is flagged" "$t" 1 "option line not allowed"
  t="$(fresh_tree "findlinks-${base}")"
  printf -- '--find-links https://evil.example/wheels\n' >>"${t}/${rel}"
  expect_finding "${rel}: a find-links line is flagged" "$t" 1 "option line not allowed"
  t="$(fresh_tree "r-${base}")"
  printf -- '-r other.txt\n' >>"${t}/${rel}"
  expect_finding "${rel}: a -r line is flagged" "$t" 1 "option line not allowed"
  t="$(fresh_tree "url-${base}")"
  printf 'evil @ https://evil.example/evil-1.0-py3-none-any.whl \\\n    --hash=sha256:%s\n' "$zeros64" >>"${t}/${rel}"
  expect_finding "${rel}: a URL requirement is flagged" "$t" 1 "URL or direct reference"
  t="$(fresh_tree "range-${base}")"
  printf 'otherpkg>=1.0 \\\n    --hash=sha256:%s\n' "$zeros64" >>"${t}/${rel}"
  expect_finding "${rel}: a version range is flagged" "$t" 1 "not a pinned"
  t="$(fresh_tree "short-hash-${base}")"
  printf 'otherpkg==1.0.0 \\\n    --hash=sha256:%s\n' "$zeros63" >>"${t}/${rel}"
  expect_finding "${rel}: a 63-digit hash is flagged" "$t" 1 "malformed hash"
  t="$(fresh_tree "upper-hash-${base}")"
  printf 'otherpkg==1.0.0 \\\n    --hash=sha256:%s\n' "$upper64" >>"${t}/${rel}"
  expect_finding "${rel}: an uppercase hash is flagged" "$t" 1 "malformed hash"
  t="$(fresh_tree "md5-${base}")"
  printf 'otherpkg==1.0.0 \\\n    --hash=md5:%s\n' "$zeros64" >>"${t}/${rel}"
  expect_finding "${rel}: a non-sha256 hash is flagged" "$t" 1 "malformed hash"
  t="$(fresh_tree "trailing-${base}")"
  printf 'otherpkg==1.0.0 \\\n    --hash=sha256:%s \\\n    --trusted-host evil.example\n' "$zeros64" >>"${t}/${rel}"
  expect_finding "${rel}: a token after the hashes is flagged" "$t" 1 "unexpected token"
  t="$(fresh_tree "missing-${base}")"
  rm -f "${t:?}/${rel:?}"
  expect_finding "${rel}: a missing file fails closed" "$t" 2 "is missing or unreadable"
done

echo "wait-for-commit-check .in against .txt:"
t="$(fresh_tree wait-version)"
mutate "$t" "$wait_in" 's.replace("requests==2.32.4", "requests==2.32.5")'
expect_finding "a different version in the .in file is flagged" "$t" 1 "is not pinned the same way"
t="$(fresh_tree wait-new)"
printf 'newpkg==1.0.0\n' >>"${t}/${wait_in}"
expect_finding "a pin in the .in file that is missing in the .txt is flagged" "$t" 1 "newpkg==1.0.0"
t="$(fresh_tree wait-unpinned)"
printf 'requests\n' >>"${t}/${wait_in}"
expect_finding "an unpinned top-level requirement is flagged" "$t" 1 "not pinned as name==version"
t="$(fresh_tree wait-case)"
mutate "$t" "$wait_in" 's.replace("requests==", "Requests==")'
expect_ok "the comparison ignores the case of the name" "$t"
t="$(fresh_tree wait-missing-in)"
rm -f "${t:?}/${wait_in:?}"
expect_finding "a missing .in file fails closed" "$t" 2 "is missing or unreadable"

if ((failures > 0)); then
  echo "check-ci-requirements tests FAILED (${failures} of ${n} checks)."
  exit 1
fi
echo "check-ci-requirements tests: all ${n} checks passed."
