#!/usr/bin/env bash

##############################################################################
# Workflow supply-chain guard. Fails when a GitHub workflow, composite action
# or CI script
#   - pipes a download into a shell/interpreter (curl|wget ... | bash/sh/python...,
#     bash <(curl ...), sh -c "$(curl ...)"),
#   - runs the install.python-poetry.org installer,
#   - fetches from moving branches (raw.githubusercontent.com/<owner>/<repo>/main/...),
#   - uses stable.txt / "latest" selectors for downloads.
# Use .github/scripts/download-verified.sh (digest-pinned) or a pinned composite
# action instead (see .github/actions/setup-k3d, setup-kubectl, install-poetry).
#
# A line that is intentionally exempt (data only, never executed) can carry a
# trailing "# ci-guard-allow: <reason>" comment.
#
# Usage:
#   check-workflow-downloads.sh              scan .github/workflows, actions, scripts
#   check-workflow-downloads.sh <file>...    scan the given files
#   check-workflow-downloads.sh --self-test  prove the rules flag bad and pass good patterns
##############################################################################

set -o nounset
set -o errexit
set -E
set -o pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
github_dir="$(cd -- "${script_dir}/.." && pwd)"

# Prints "<file>:<line>: [<rule>] <text>" for each violation; exit status 0 always.
scan_file() {
  awk -v file="$1" '
    function check(text, lineno,    t) {
      if (text ~ /ci-guard-allow:/) return
      t = text
      if (t ~ /^[[:space:]]*#/) return
      # Rule: pipe a download into a shell or interpreter.
      if (t ~ /(curl|wget)[^#]*\|[[:space:]]*(sudo[[:space:]]+)?(env[[:space:]]+)?([A-Za-z_][A-Za-z0-9_]*=[^[:space:]]*[[:space:]]+)*([^[:space:]|]*\/)?(bash|sh|zsh|dash|ksh|python[0-9.]*|perl|ruby|node)([[:space:]]|;|$)/)
        report("pipe-to-interpreter", lineno, t)
      # Rule: execute the output of a download via process/command substitution.
      if (t ~ /(eval|bash|sh|zsh|source|python[0-9.]*)[^;|#]*(\$\(|<\(|`)[[:space:]]*(curl|wget)/)
        report("exec-of-download-substitution", lineno, t)
      # Rule: the remote Poetry installer script.
      if (t ~ /install\.python-poetry\.org/)
        report("remote-installer", lineno, t)
      # Rule: moving branches as a download source.
      if (t ~ /raw\.githubusercontent\.com\/[^\/[:space:]]+\/[^\/[:space:]]+\/(refs\/heads\/)?(main|master|HEAD|develop|dev)\// || \
          t ~ /github\.com\/[^\/[:space:]]+\/[^\/[:space:]]+\/(raw|archive)\/(refs\/heads\/)?(main|master|HEAD)([\/.]|$)/)
        report("moving-branch-download", lineno, t)
      # Rule: stable.txt / latest selectors.
      if (t ~ /stable(-[0-9.]+)?\.txt/ || t ~ /\/releases\/latest/ || t ~ /\/latest\/download/ || \
          (t ~ /(curl|wget)/ && t ~ /https?:\/\/[^[:space:]"\x27]*\/latest([\/?"\x27[:space:]]|$)/))
        report("mutable-latest-selector", lineno, t)
    }
    function report(rule, lineno, text) {
      gsub(/^[[:space:]]+/, "", text)
      printf "%s:%d: [%s] %s\n", file, lineno, rule, text
    }
    {
      # Join backslash-continued lines so "curl ... \ <newline> | bash" is seen as one command.
      if (buf == "") start = NR
      line = $0
      if (line ~ /\\[[:space:]]*$/) { sub(/\\[[:space:]]*$/, " ", line); buf = buf line; next }
      buf = buf line
      check(buf, start)
      buf = ""
    }
    END { if (buf != "") check(buf, start) }
  ' "$1"
}

scan_files() {
  local found=0 out f
  for f in "$@"; do
    out="$(scan_file "$f")"
    if [[ -n "$out" ]]; then
      printf '%s\n' "$out"
      found=1
    fi
  done
  return "$found"
}

default_targets() {
  find "${github_dir}/workflows" "${github_dir}/actions" -type f \( -name '*.yml' -o -name '*.yaml' \)
  # Scripts, except this guard and its tests (which contain the patterns as test data).
  find "${github_dir}/scripts" -type f -name '*.sh' \
    -not -name 'check-workflow-downloads.sh' -not -path '*/tests/*'
}

# The fixtures below are literal text on purpose: nothing in them may expand.
# shellcheck disable=SC2016
self_test() {
  local dir failures=0
  dir="$(mktemp -d)"

  # expect_flagged <name> <rule> <content>
  expect_flagged() {
    printf '%s\n' "$3" >"${dir}/$1"
    if grep -q "\[$2\]" <<<"$(scan_file "${dir}/$1")"; then
      echo "  ok   flagged  [$2] $1"
    else
      echo "  FAIL not flagged [$2] $1"
      failures=$((failures + 1))
    fi
  }
  # expect_clean <name> <content>
  expect_clean() {
    printf '%s\n' "$2" >"${dir}/$1"
    if [[ -z "$(scan_file "${dir}/$1")" ]]; then
      echo "  ok   clean    $1"
    else
      echo "  FAIL wrongly flagged $1: $(scan_file "${dir}/$1")"
      failures=$((failures + 1))
    fi
  }

  echo "Bad patterns (must be flagged):"
  expect_flagged poetry-installer pipe-to-interpreter \
    '        curl -sSL https://install.python-poetry.org | python3 -'
  expect_flagged poetry-installer-rule remote-installer \
    '        curl -sSL https://install.python-poetry.org -o install.py'
  expect_flagged k3d-installer pipe-to-interpreter \
    '        curl -s https://raw.githubusercontent.com/k3d-io/k3d/main/install.sh | TAG=${K3D_VERSION} bash'
  expect_flagged k3d-installer-branch moving-branch-download \
    '        curl -s https://raw.githubusercontent.com/k3d-io/k3d/main/install.sh | TAG=${K3D_VERSION} bash'
  expect_flagged wget-sudo-sh pipe-to-interpreter \
    '        wget -qO- https://example.com/i.sh | sudo sh'
  expect_flagged curl-env-bash pipe-to-interpreter \
    '        curl -fsSL https://example.com/i.sh | env FOO=1 /bin/bash -s -- --yes'
  expect_flagged process-substitution exec-of-download-substitution \
    '        bash <(curl -s https://example.com/i.sh)'
  expect_flagged command-substitution exec-of-download-substitution \
    '        sh -c "$(curl -fsSL https://example.com/i.sh)"'
  expect_flagged continuation-line pipe-to-interpreter \
    $'        curl -sSL https://example.com/i.sh \\\n          | bash'
  expect_flagged kubectl-stable mutable-latest-selector \
    '        curl -LO "https://storage.googleapis.com/kubernetes-release/release/$(curl -s https://storage.googleapis.com/kubernetes-release/release/stable.txt)/bin/linux/amd64/kubectl"'
  expect_flagged dl-k8s-stable mutable-latest-selector \
    '        VERSION=$(curl -L -s https://dl.k8s.io/release/stable-1.31.txt)'
  expect_flagged releases-latest-download mutable-latest-selector \
    '        curl -L https://github.com/org/tool/releases/latest/download/tool -o tool'
  expect_flagged url-latest mutable-latest-selector \
    '        curl -L https://example.com/tool/latest -o tool'
  expect_flagged raw-main-branch moving-branch-download \
    '        curl -sSL https://raw.githubusercontent.com/org/repo/main/script.sh -o script.sh'
  expect_flagged raw-refs-heads-main moving-branch-download \
    '        kubectl apply -f https://raw.githubusercontent.com/org/repo/refs/heads/main/crd.yaml'

  echo "Good patterns (must not be flagged):"
  expect_clean composite-actions \
    $'      - uses: ./.github/actions/setup-k3d\n      - uses: org/repo/.github/actions/setup-kubectl@main\n      - uses: ./.github/actions/install-poetry'
  expect_clean verified-download \
    $'        .github/scripts/download-verified.sh \\\n          --url https://github.com/k3d-io/k3d/releases/download/v5.9.0/k3d-linux-amd64 \\\n          --sha256 06d8f25bc3a971c4eb29e0ff08429b180402db0f4dec838c9eac427e296800a0 \\\n          --output "$RUNNER_TEMP/bin/k3d"'
  expect_clean pinned-kubectl-url \
    '        url="https://dl.k8s.io/release/v1.31.0/bin/linux/amd64/kubectl"'
  expect_clean curl-into-grep \
    '            if curl -s -o /dev/null -w "%{http_code}" http://localhost:32000/readyz | grep -q 200; then'
  expect_clean curl-into-jq \
    '        curl -sS https://api.example.com/x | jq .'
  expect_clean curl-into-shasum \
    '        curl -sSL https://example.com/f.tgz | shasum -a 256'
  expect_clean raw-at-commit-sha \
    '        curl -sSL https://raw.githubusercontent.com/org/repo/0123456789abcdef0123456789abcdef01234567/script.sh -o script.sh'
  expect_clean comment-only \
    '        # historically: curl -sSL https://install.python-poetry.org | python3 -'
  expect_clean explicit-allow \
    '        kubectl apply -f https://raw.githubusercontent.com/org/repo/refs/heads/main/crd.yaml # ci-guard-allow: data-only manifest'
  expect_clean pip-install-hashes \
    '        python -m pip install --require-hashes -r .github/ci-tools/poetry-requirements.txt'

  rm -rf -- "$dir"
  if ((failures > 0)); then
    echo "Self-test FAILED (${failures} case(s))."
    return 1
  fi
  echo "Self-test passed."
}

main() {
  if [[ "${1:-}" == "--self-test" ]]; then
    self_test
    return
  fi
  local files=()
  if [[ $# -gt 0 ]]; then
    files=("$@")
  else
    while IFS= read -r f; do files+=("$f"); done < <(default_targets)
  fi
  if scan_files "${files[@]}"; then
    echo "check-workflow-downloads: OK (${#files[@]} files scanned)"
  else
    echo "check-workflow-downloads: FAILED - remote content must be digest-verified before it is executed." >&2
    echo "See .github/scripts/check-workflow-downloads.sh for the rules and allowed alternatives." >&2
    return 1
  fi
}

main "$@"
