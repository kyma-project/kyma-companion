#!/usr/bin/env bash

##############################################################################
# Workflow supply-chain lint. THIS IS A HEURISTIC LINT, NOT A SECURITY BOUNDARY.
# It catches the common shapes of unverified remote execution so they do not
# creep back in by accident; it does not and cannot prove a workflow safe, and a
# determined author can evade it. Do not rely on it as a control. The real
# protection is review plus the digest-verified helpers it points to.
#
# What it flags in GitHub workflows, composite actions and CI scripts:
#   - a download piped into a shell/interpreter (curl|wget ... | bash/sh/python/
#     pwsh/..., also through sudo/env/xargs wrappers, quoted or parenthesised
#     interpreters, and across physical lines ending in | && || or a backslash),
#   - executing a download via bash <(curl ...), source <(...), ". <(...)" or
#     sh -c "$(curl ...)",
#   - the install.python-poetry.org installer,
#   - fetches from moving branches (raw.githubusercontent.com/<owner>/<repo>/main/...),
#   - stable.txt / "latest" selectors for downloads,
#   - Helm charts that are not a local archive: "helm repo add", and "helm install|upgrade" whose
#     command has no local "*.tgz" argument (a repository or oci:// reference, a URL, a bare
#     variable or a chart directory). Download the archive with download-verified.sh (see
#     .github/scripts/install-helm-chart.sh) and install that file.
# Use .github/scripts/download-verified.sh (digest-pinned) or a pinned composite
# action instead (see .github/actions/setup-k3d, setup-kubectl, install-poetry).
#
# KNOWN NOT DETECTED (non-exhaustive):
#   - download to a file, then run it (curl -o x.sh ...; bash x.sh),
#   - pip/pipx install from VCS URLs, direct URLs or without --require-hashes,
#   - other ecosystems and package managers: npx / npm i -g, go install ...@latest,
#     cargo install, gem, apt/brew repositories, docker images by tag, "helm pull" / "helm template",
#   - obfuscated or indirect forms (variables holding the URL or the interpreter,
#     base64, heredocs, scripts generated at run time, actions fetching code).
#
# Exemption: a line that is intentionally exempt can carry a TRAILING shell
# comment "# ci-guard-allow: <non-empty reason>". The marker only counts when
# the "#" starts a comment (outside quotes, preceded by whitespace) and the
# comment starts with the marker; it exempts findings only if EVERY physical
# line of the joined command carries it, so a marker on one continuation line
# can never exempt the other lines. Every exempted finding is printed as an
# "ALLOWED" line so it stays visible in the CI log.
#
# Maintaining the guard:
#   - Run it: "check-workflow-downloads.sh" scans the repository; "--self-test" proves every rule
#     against the fixtures in self_test() below; .github/scripts/tests/test-check-workflow-downloads.sh
#     proves it fails closed. CI runs all three (lint-workflows.yml, job "download-guard").
#   - Add a rule or a case: add a fixture to self_test() FIRST (expect_flagged <name> <rule> <text>
#     for something that must be flagged, expect_clean <name> <text> for something that must pass,
#     expect_allowed for an exempted one), see it fail with --self-test, then change the awk rules.
#     Add a "good" fixture for every new "bad" one so the rule does not over-match.
#   - "# ci-guard-allow: <reason>" exempts ONE command and prints it in the CI log. It is not a way to
#     silence the guard: use it only for content that is data-only or otherwise unable to run code
#     and say why in the reason. A pull request that adds one needs an explicit justification
#     from its author and the approval of a reviewer who has read that reason. Prefer
#     download-verified.sh, a pinned composite action or a pinned URL over an exemption.
#   - Pins (versions and digests) are bumped as described in .github/ci-tools/pins.env,
#     .github/ci-tools/poetry-requirements.in and
#     scripts/python/wait-for-commit-check/requirements.in.
#
# Usage:
#   check-workflow-downloads.sh              scan .github/workflows, actions, scripts
#   check-workflow-downloads.sh <file>...    scan the given files
#   check-workflow-downloads.sh --self-test  prove the rules flag bad and pass good patterns
#
# Portability: the awk program sticks to POSIX awk (no gawk extensions, no
# regex intervals, no \x escapes) so it runs on BSD awk (macOS), mawk and gawk.
##############################################################################

set -o nounset
set -o errexit
set -E
set -o pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
github_dir="$(cd -- "${script_dir}/.." && pwd)"

# Prints, for each finding, either
#   "<file>:<line>: [<rule>] <text>"           a violation, or
#   "ALLOWED <file>:<line>: [<rule>] <text>  (reason: <reason>)"   an exempted finding.
# Exit status is the scanner's: 0 when the file was scanned (whether or not there were
# findings), non-zero when it could not be scanned (unreadable or missing file, awk missing
# or failing). Callers MUST check it: this function is typically run in "$(...)", and a
# failure that is not checked would look like "no findings".
scan_file() {
  if [[ ! -f "$1" || ! -r "$1" ]]; then
    echo "check-workflow-downloads: '$1' is not a readable regular file" >&2
    return 1
  fi
  awk -v file="$1" '
    BEGIN {
      sq = "\047"
      ws = "[[:space:]]"
      # Flag (optionally followed by one argument), or VAR=value, after sudo/env/xargs/...
      argre = ws "+-[^[:space:]]+(" ws "+[^-[:space:]|;&()][^[:space:]|;&()]*)?"
      asg = "[A-Za-z_][A-Za-z0-9_]*=[^[:space:]]*"
      wrapper = "(([^[:space:]|\"" sq "]*/)?(sudo|env|xargs|exec|command|nohup|time|nice)(" argre "|" ws "+" asg ")*" ws "+|" asg ws "+)"
      interp = "(bash|sh|zsh|dash|ksh|csh|tcsh|fish|python[0-9.]*|pypy[0-9.]*|perl|ruby|node|deno|bun|php|pwsh|powershell)"
      pipe_re = "(curl|wget).*(^|[^|])\\|" ws "*" wrapper "*[({]?" ws "*[\"" sq "]?([^[:space:]|\"" sq "]*/)?" interp "([\"" sq ")};&]|" ws "|$)"
      getter = ws "*((sudo|env)" ws "+)?([^[:space:]]*/)?(curl|wget)"
      subst_re = "(^|[^A-Za-z0-9_])(eval|bash|sh|zsh|dash|ksh|source|python[0-9.]*|perl|ruby|node|pwsh|powershell)[^;|]*(\\$[(]|<[(]|`)" getter
      dot_re = "(^|[[:space:];&|(])[.]" ws "+[^;|]*<[(]" getter
      # helm: a repository registration, or an install/upgrade of anything but a local .tgz archive.
      helm_repo_re = "(^|[^A-Za-z0-9_./-])helm" ws "+repo" ws "+add([[:space:]]|$)"
      helm_inst_re = "(^|[^A-Za-z0-9_./-])helm" ws "+([^|;&]*" ws ")?(install|upgrade)([[:space:]]|$)"
      # A token that ends in .tgz and has no ":" or "=" (so no URL and no "--set x=y.tgz").
      tgz_re = "(^|" ws ")[\"" sq "]?[^[:space:]:=\"" sq "]*[.]tgz[\"" sq "]?(" ws "|$)"
      latest_re = "https?://[^[:space:]\"" sq "]*/latest([/?\"" sq "]|" ws "|$)"
    }
    # Split a physical line into code and a trailing shell comment. A "#" starts a
    # comment only outside quotes and when preceded by whitespace (or at line start),
    # so "#" inside URLs and quoted strings is never treated as a comment.
    function split_comment(line,    i, n, c, in_s, in_d, prev) {
      in_s = 0; in_d = 0; prev = " "; n = length(line)
      code = line; cmt = ""
      for (i = 1; i <= n; i++) {
        c = substr(line, i, 1)
        if (c == "\\" && !in_s) { i++; prev = "x"; continue }
        if (c == sq && !in_d) in_s = !in_s
        else if (c == "\"" && !in_s) in_d = !in_d
        else if (c == "#" && !in_s && !in_d && prev ~ /[[:space:]]/) {
          code = substr(line, 1, i - 1); cmt = substr(line, i)
          return
        }
        prev = c
      }
    }
    function check(text, lineno,    t, rest) {
      t = text
      # Rule: pipe a download into a shell or interpreter.
      if (t ~ pipe_re)
        report("pipe-to-interpreter", lineno, t)
      # Rule: execute the output of a download via process/command substitution.
      if (t ~ subst_re || t ~ dot_re)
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
          (t ~ /(curl|wget)/ && t ~ latest_re))
        report("mutable-latest-selector", lineno, t)
      # Rule: Helm charts must be installed from a verified local archive, not a repository.
      if (t ~ helm_repo_re)
        report("unpinned-helm-chart", lineno, t)
      if (match(t, helm_inst_re)) {
        rest = substr(t, RSTART)
        sub(/[|;&].*$/, "", rest)
        if (rest !~ tgz_re)
          report("unpinned-helm-chart", lineno, t)
      }
    }
    function report(rule, lineno, text) {
      gsub(/^[[:space:]]+/, "", text)
      gsub(/[[:space:]]+$/, "", text)
      if (allowed_all)
        printf "ALLOWED %s:%d: [%s] %s  (reason: %s)\n", file, lineno, rule, text, reasons
      else
        printf "%s:%d: [%s] %s\n", file, lineno, rule, text
    }
    {
      split_comment($0)
      trimmed = code
      sub(/[[:space:]]+$/, "", trimmed)
      # Blank and comment-only lines neither start nor end a joined command.
      if (trimmed ~ /^[[:space:]]*$/) next
      if (buf == "") { start = NR; allowed_all = 1; reasons = "" }
      if (cmt ~ /^#[[:space:]]*ci-guard-allow:[[:space:]]*[^[:space:]]/) {
        r = cmt
        sub(/^#[[:space:]]*ci-guard-allow:[[:space:]]*/, "", r)
        reasons = (reasons == "" ? r : reasons "; " r)
      } else {
        allowed_all = 0
      }
      # Join continued commands: a line ending in a backslash, |, && or || continues on the
      # next one, so "curl ... |" followed by "bash" is seen as one pipeline. A YAML block
      # scalar header ("run: |") is not a continuation.
      yaml_header = (trimmed ~ /:[[:space:]]*[|>][-+0-9]*$/ || trimmed ~ /^[[:space:]]*-[[:space:]]+[|>][-+0-9]*$/)
      cont = 0
      if (trimmed ~ /\\$/) { sub(/\\$/, "", trimmed); cont = 1 }
      else if (!yaml_header && trimmed ~ /(\|\||&&|\|)$/) cont = 1
      buf = buf trimmed " "
      if (cont) next
      check(buf, start)
      buf = ""
    }
    END { if (buf != "") check(buf, start) }
  ' "$1"
}

# Prints violations and exempted ("ALLOWED") findings. Returns 0 when nothing was found, 1 when
# there is any violation and 2 when any file could not be scanned (fail closed: a file that
# was not scanned must never count as clean; 2 takes precedence over 1). Do not call this in
# an "if" or after "||"/"&&" without capturing the status: that disables errexit in here.
scan_files() {
  local found=0 failed=0 out f status
  for f in "$@"; do
    if ! out="$(scan_file "$f")"; then
      printf 'check-workflow-downloads: ERROR: could not scan %s\n' "$f" >&2
      failed=1
      continue
    fi
    if [[ -n "$out" ]]; then
      printf '%s\n' "$out"
      status=0
      grep -qv '^ALLOWED ' <<<"$out" || status=$?
      case "$status" in
        0) found=1 ;;
        1) ;; # only ALLOWED lines
        *)
          printf 'check-workflow-downloads: ERROR: could not evaluate the findings of %s\n' "$f" >&2
          failed=1
          ;;
      esac
    fi
  done
  if ((failed)); then
    return 2
  fi
  return "$found"
}

# Prints the files scanned by default. Fails (non-zero) if a search directory cannot be read.
default_targets() {
  find "${github_dir}/workflows" "${github_dir}/actions" -type f \( -name '*.yml' -o -name '*.yaml' \) || return 1
  # Scripts, except this guard and its tests (which contain the patterns as test data).
  find "${github_dir}/scripts" -type f -name '*.sh' \
    -not -name 'check-workflow-downloads.sh' -not -path '*/tests/*' || return 1
}

# The fixtures below are literal text on purpose: nothing in them may expand.
# shellcheck disable=SC2016
self_test() {
  local dir failures=0 cases=0 scan_out
  dir="$(mktemp -d)"

  # scan_fixture <name>: scans the fixture into $scan_out. A scanner failure fails the case
  # (returns 1) instead of looking like "no findings".
  scan_fixture() {
    if ! scan_out="$(scan_file "${dir}/$1")"; then
      echo "  FAIL scanner error on $1"
      return 1
    fi
  }

  # expect_flagged <name> <rule> <content>: a violation of <rule> must be reported.
  expect_flagged() {
    cases=$((cases + 1))
    printf '%s\n' "$3" >"${dir}/$1"
    if ! scan_fixture "$1"; then
      failures=$((failures + 1))
    elif grep -q "\[$2\]" <<<"$(grep -v '^ALLOWED ' <<<"$scan_out" || true)"; then
      echo "  ok   flagged  [$2] $1"
    else
      echo "  FAIL not flagged [$2] $1"
      failures=$((failures + 1))
    fi
  }
  # expect_clean <name> <content>: no violation and nothing exempted.
  expect_clean() {
    cases=$((cases + 1))
    printf '%s\n' "$2" >"${dir}/$1"
    if ! scan_fixture "$1"; then
      failures=$((failures + 1))
    elif [[ -z "$scan_out" ]]; then
      echo "  ok   clean    $1"
    else
      echo "  FAIL wrongly flagged $1: ${scan_out}"
      failures=$((failures + 1))
    fi
  }
  # expect_allowed <name> <rule> <content>: no violation, and the exemption is printed.
  expect_allowed() {
    cases=$((cases + 1))
    printf '%s\n' "$3" >"${dir}/$1"
    if ! scan_fixture "$1"; then
      failures=$((failures + 1))
    elif ! grep -q '^ALLOWED ' <<<"$scan_out" || grep -qv '^ALLOWED ' <<<"$scan_out"; then
      echo "  FAIL not (only) allowed [$2] $1: ${scan_out}"
      failures=$((failures + 1))
    elif grep -q "^ALLOWED .*\[$2\]" <<<"$scan_out"; then
      echo "  ok   allowed  [$2] $1"
    else
      echo "  FAIL not (only) allowed [$2] $1: ${scan_out}"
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
  expect_flagged kubectl-stable mutable-latest-selector \
    '        curl -LO "https://storage.googleapis.com/kubernetes-release/release/$(curl -s https://storage.googleapis.com/kubernetes-release/release/stable.txt)/bin/linux/amd64/kubectl"'
  expect_flagged dl-k8s-stable mutable-latest-selector \
    '        VERSION=$(curl -L -s https://dl.k8s.io/release/stable-1.31.txt)'
  expect_flagged releases-latest-download mutable-latest-selector \
    '        curl -L https://github.com/org/tool/releases/latest/download/tool -o tool'
  expect_flagged url-latest mutable-latest-selector \
    '        curl -L https://example.com/tool/latest -o tool'
  expect_flagged url-latest-quoted mutable-latest-selector \
    "        curl -L 'https://example.com/tool/latest' -o tool"
  expect_flagged raw-main-branch moving-branch-download \
    '        curl -sSL https://raw.githubusercontent.com/org/repo/main/script.sh -o script.sh'
  expect_flagged raw-refs-heads-main moving-branch-download \
    '        kubectl apply -f https://raw.githubusercontent.com/org/repo/refs/heads/main/crd.yaml'

  echo "Bad patterns: Helm charts that are not a verified local archive (must be flagged):"
  expect_flagged helm-repo-add unpinned-helm-chart \
    '        helm repo add redis-stack https://redis-stack.github.io/helm-redis-stack/'
  expect_flagged helm-repo-add-force unpinned-helm-chart \
    '        helm repo add --force-update redis-stack https://redis-stack.github.io/helm-redis-stack/'
  expect_flagged helm-install-repo-chart unpinned-helm-chart \
    '        helm install --wait redis-stack redis-stack/redis-stack --set auth.enabled=false -n redis'
  expect_flagged helm-install-repo-chart-version unpinned-helm-chart \
    '        helm install redis-stack redis-stack/redis-stack --version 0.4.21 -n redis'
  expect_flagged helm-upgrade-install-repo-chart unpinned-helm-chart \
    '        helm upgrade --install redis-stack redis-stack/redis-stack -n redis'
  expect_flagged helm-install-oci unpinned-helm-chart \
    '        helm install x oci://ghcr.io/org/charts/x --version 1.2.3'
  expect_flagged helm-install-url unpinned-helm-chart \
    '        helm install x https://example.com/charts/x-1.2.3.tgz'
  expect_flagged helm-install-variable unpinned-helm-chart \
    '        helm install x "$CHART" -n redis'
  expect_flagged helm-install-local-directory unpinned-helm-chart \
    '        helm install x ./chart -f ./values.yaml'
  expect_flagged helm-install-values-tgz-lookalike unpinned-helm-chart \
    '        helm install x repo/x --set chart=x.tgz'
  expect_flagged helm-global-flag-then-install unpinned-helm-chart \
    '        helm --kube-context k3d-test install x repo/x'
  expect_flagged helm-install-after-and unpinned-helm-chart \
    '        kubectl create namespace redis && helm install x repo/x -n redis'
  expect_flagged helm-install-multiline unpinned-helm-chart \
    $'        helm install --wait x \\\n          repo/x -n redis'
  expect_flagged helm-install-with-local-tgz-in-other-command unpinned-helm-chart \
    '        helm install x repo/x -n redis; tar -czf out.tgz data'

  echo "Bad patterns: multi-line commands (must be flagged):"
  expect_flagged continuation-backslash pipe-to-interpreter \
    $'        curl -sSL https://example.com/i.sh \\\n          | bash'
  expect_flagged continuation-trailing-pipe pipe-to-interpreter \
    $'        curl -sSL https://example.com/i.sh |\n          bash'
  expect_flagged continuation-pipe-backslash pipe-to-interpreter \
    $'        curl -sSL https://example.com/i.sh | \\\n          sudo -E bash -s'
  expect_flagged continuation-and-and pipe-to-interpreter \
    $'        cd /tmp &&\n        curl -sSL https://example.com/i.sh |\n        sh'
  expect_flagged continuation-with-comment-line pipe-to-interpreter \
    $'        curl -sSL https://example.com/i.sh |\n        # run it\n        bash'

  echo "Bad patterns: interpreter variants (must be flagged):"
  expect_flagged sudo-E pipe-to-interpreter '        curl -fsSL https://example.com/i.sh | sudo -E bash'
  expect_flagged sudo-H pipe-to-interpreter '        curl -fsSL https://example.com/i.sh | sudo -H bash -s'
  expect_flagged sudo-u-root pipe-to-interpreter '        curl -fsSL https://example.com/i.sh | sudo -u root bash'
  expect_flagged sudo-flags-env pipe-to-interpreter '        curl -fsSL https://example.com/i.sh | sudo -E -H env -i FOO=1 /bin/bash'
  expect_flagged env-path pipe-to-interpreter '        curl -fsSL https://example.com/i.sh | /usr/bin/env bash'
  expect_flagged env-flags pipe-to-interpreter '        curl -fsSL https://example.com/i.sh | env -i bash'
  expect_flagged quoted-interpreter pipe-to-interpreter '        curl -fsSL https://example.com/i.sh | "bash"'
  expect_flagged single-quoted-interpreter pipe-to-interpreter "        curl -fsSL https://example.com/i.sh | 'sh' -s"
  expect_flagged xargs-bash pipe-to-interpreter '        curl -fsSL https://example.com/i.sh | xargs bash'
  expect_flagged xargs-flags-bash pipe-to-interpreter '        curl -fsSL https://example.com/i.sh | xargs -0 -I{} bash -c {}'
  expect_flagged subshell-bash pipe-to-interpreter '        curl -fsSL https://example.com/i.sh | (bash)'
  expect_flagged brace-group-bash pipe-to-interpreter '        curl -fsSL https://example.com/i.sh | { bash; }'
  expect_flagged pwsh pipe-to-interpreter '        curl -fsSL https://example.com/i.ps1 | pwsh -Command -'
  expect_flagged perl pipe-to-interpreter '        wget -qO- https://example.com/i.pl | perl'
  expect_flagged tee-then-bash pipe-to-interpreter '        curl -fsSL https://example.com/i.sh | tee /tmp/i.sh | bash'
  expect_flagged dot-process-substitution exec-of-download-substitution '        . <(curl -fsSL https://example.com/i.sh)'
  expect_flagged source-process-substitution exec-of-download-substitution '        source <(curl -fsSL https://example.com/i.sh)'
  expect_flagged sudo-bash-process-substitution exec-of-download-substitution '        sudo bash <(wget -qO- https://example.com/i.sh)'
  expect_flagged eval-command-substitution exec-of-download-substitution '        eval "$(curl -fsSL https://example.com/i.sh)"'
  expect_flagged backtick-substitution exec-of-download-substitution '        sh -c "`curl -fsSL https://example.com/i.sh`"'
  expect_flagged trailing-comment-does-not-hide pipe-to-interpreter '        curl -fsSL https://example.com/i.sh | bash # looks fine'

  echo "Bad patterns: ci-guard-allow misuse (must be flagged):"
  expect_flagged allow-in-url pipe-to-interpreter \
    '        curl "https://x.io/ci-guard-allow:/i.sh" | bash'
  expect_flagged allow-in-url-hash pipe-to-interpreter \
    '        curl https://x.io/a#ci-guard-allow:reason | bash'
  expect_flagged allow-in-quoted-string pipe-to-interpreter \
    '        curl https://x.io/i.sh | bash -c "echo # ci-guard-allow: reason"'
  expect_flagged allow-empty-reason pipe-to-interpreter \
    '        curl https://x.io/i.sh | bash # ci-guard-allow:'
  expect_flagged allow-blank-reason pipe-to-interpreter \
    '        curl https://x.io/i.sh | bash # ci-guard-allow:   '
  expect_flagged allow-not-a-comment pipe-to-interpreter \
    '        curl https://x.io/i.sh | bash ci-guard-allow: reason'
  expect_flagged allow-only-on-last-line pipe-to-interpreter \
    $'        curl -sSL https://x.io/i.sh |\n          bash # ci-guard-allow: reason'
  expect_flagged allow-only-on-first-line pipe-to-interpreter \
    $'        curl -sSL https://x.io/i.sh | # ci-guard-allow: reason\n          bash'
  expect_flagged allow-on-other-line-only moving-branch-download \
    $'        echo start # ci-guard-allow: harmless\n        curl -sSL https://raw.githubusercontent.com/org/repo/main/x.sh -o x.sh'

  echo "Allowed patterns (exempted and printed, not violations):"
  expect_allowed explicit-allow moving-branch-download \
    '        kubectl apply -f https://raw.githubusercontent.com/org/repo/refs/heads/main/crd.yaml # ci-guard-allow: data-only manifest'
  expect_allowed explicit-allow-no-space-after-hash pipe-to-interpreter \
    '        curl -fsSL https://example.com/i.sh | bash #ci-guard-allow: reviewed one-off'
  expect_allowed explicit-allow-after-yaml-block-header pipe-to-interpreter \
    $'        run: |\n          curl -fsSL https://example.com/i.sh | bash # ci-guard-allow: reviewed one-off'
  expect_allowed explicit-allow-all-lines pipe-to-interpreter \
    $'        curl -sSL https://x.io/i.sh | # ci-guard-allow: reason one\n          bash # ci-guard-allow: reason two'

  expect_allowed helm-repo-add-allowed unpinned-helm-chart \
    '        helm repo add stable https://charts.example.com/ # ci-guard-allow: read-only lookup, nothing is installed from it'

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
  expect_clean curl-into-sha256sum-multiline \
    $'        curl -sSL https://example.com/f.tgz |\n          sha256sum -c checksums.txt'
  expect_clean curl-into-shfmt \
    '        curl -sSL https://example.com/f.sh | shfmt -d'
  expect_clean curl-or-fallback \
    '        curl -fsS https://example.com/f || echo "download failed"; sh -n script.sh'
  expect_clean raw-at-commit-sha \
    '        curl -sSL https://raw.githubusercontent.com/org/repo/0123456789abcdef0123456789abcdef01234567/script.sh -o script.sh'
  expect_clean crd-at-commit-sha \
    '        kubectl apply -f https://raw.githubusercontent.com/org/repo/0123456789abcdef0123456789abcdef01234567/config/crd/bases/x.yaml'
  expect_clean raw-at-tag \
    '        curl -sSL https://raw.githubusercontent.com/org/repo/v1.2.3/script.sh -o script.sh'
  expect_clean archive-at-tag \
    '        curl -sSL https://github.com/org/repo/archive/refs/tags/v1.2.3.tar.gz -o repo.tgz'
  expect_clean release-at-tag \
    '        curl -sSL https://github.com/org/repo/releases/download/v1.2.3/tool -o tool'
  expect_clean helm-install-local-archive \
    '        helm install --wait redis-stack ./redis-stack-0.4.21.tgz --set auth.enabled=false -n redis'
  expect_clean helm-install-local-archive-quoted-var \
    '        helm install "$release" "${work_dir}/redis-stack-0.4.21.tgz" --namespace "$namespace"'
  expect_clean helm-upgrade-install-local-archive \
    '        helm upgrade --install x /tmp/x-1.2.3.tgz -n redis'
  expect_clean helm-install-archive-multiline \
    $'        helm install --wait x \\\n          ./x-1.2.3.tgz -n redis'
  expect_clean helm-read-only-commands \
    $'        helm version\n        helm list -A\n        helm status redis-stack -n redis\n        helm show chart ./x-1.2.3.tgz'
  expect_clean helm-in-a-comment \
    '        # helm install x repo/x  (no longer used)'
  expect_clean not-the-helm-command \
    '        echo "see the helm-charts install docs" && my-helm install x'
  expect_clean comment-only \
    '        # historically: curl -sSL https://install.python-poetry.org | python3 -'
  expect_clean trailing-comment-with-pattern \
    '        echo hello # was: curl -sSL https://example.com/i.sh | bash'
  expect_clean pip-install-hashes \
    '        python -m pip install --require-hashes -r .github/ci-tools/poetry-requirements.txt'
  expect_clean yaml-block-header-then-safe-lines \
    $'        run: |\n          echo start\n          curl -sS https://api.example.com/x -o x.json'

  rm -rf -- "$dir"
  if ((failures > 0)); then
    echo "Self-test FAILED (${failures} of ${cases} case(s))."
    return 1
  fi
  echo "Self-test passed (${cases} cases)."
}

main() {
  if [[ "${1:-}" == "--self-test" ]]; then
    self_test
    return
  fi
  local files=() targets f status=0
  if [[ $# -gt 0 ]]; then
    files=("$@")
  else
    # Capture first: a failing find must abort, not silently shorten the list.
    if ! targets="$(default_targets)"; then
      echo "check-workflow-downloads: ERROR: could not list the files to scan" >&2
      return 1
    fi
    while IFS= read -r f; do
      if [[ -n "$f" ]]; then
        files+=("$f")
      fi
    done <<<"$targets"
  fi
  # Scanning nothing is never "OK": it means a wrong location, not a clean repository.
  if ((${#files[@]} == 0)); then
    echo "check-workflow-downloads: ERROR: no files to scan" >&2
    return 1
  fi
  # Capture the status instead of using scan_files as an "if" condition (that would
  # disable errexit inside it).
  scan_files "${files[@]}" || status=$?
  case "$status" in
    0) echo "check-workflow-downloads: OK (${#files[@]} files scanned)" ;;
    1)
      echo "check-workflow-downloads: FAILED - remote content must be digest-verified before it is executed." >&2
      echo "See .github/scripts/check-workflow-downloads.sh for the rules and allowed alternatives." >&2
      return 1
      ;;
    *)
      echo "check-workflow-downloads: FAILED - some files could not be scanned, so the result cannot be trusted." >&2
      return 1
      ;;
  esac
}

main "$@"
