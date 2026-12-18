#!/usr/bin/env bash

##############################################################################
# Static, offline lint of the hash-pinned Python requirements that CI installs.
# It checks the things that must stay true for "pip install --require-hashes" to
# protect the jobs, so a later edit cannot quietly weaken them:
#
#   1. Every "pip install ... -r <file>" command in .github/**/*.yml|*.yaml and in
#      .github/scripts/*.sh (including .github/scripts/tests/, which workflows run, except the
#      lints themselves and this lint's own test, whose fixture text holds such commands) has
#      BOTH --require-hashes and --only-binary=:all: as standalone options.
#   2. Every requirement in the hashed requirements file
#        scripts/python/wait-for-commit-check/requirements.txt
#      is "name==version" (optionally with an environment marker) followed by at
#      least one --hash=sha256:<64 hex digits>, and the files contain no index,
#      find-links, -e, -r, -c or URL lines.
#   3. The top-level pins of scripts/python/wait-for-commit-check/requirements.in
#      are present, with the same version, in the matching .txt file.
#
# It does NOT check that the hashes are the right ones for PyPI (see the bump
# instructions in the .in file; the "Check CI downloads" workflow also runs
# "pip install --dry-run --require-hashes" on the .txt file) and it is a lint, not a
# security boundary.
#
# Usage: check-ci-requirements.sh [--root <repository root>]
# Exit status: 0 OK, 1 findings, 2 a required file is missing or unreadable.
##############################################################################

set -o nounset
set -o errexit
set -E
set -o pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd -- "${script_dir}/../.." && pwd)"
if [[ "${1:-}" == "--root" ]]; then
  [[ -n "${2:-}" ]] || { echo "check-ci-requirements: ERROR: --root needs a directory" >&2; exit 2; }
  root="$(cd -- "$2" && pwd)"
  shift 2
fi
[[ $# -eq 0 ]] || { echo "check-ci-requirements: ERROR: unknown argument: $1" >&2; exit 2; }

wait_in="scripts/python/wait-for-commit-check/requirements.in"
wait_txt="scripts/python/wait-for-commit-check/requirements.txt"

problems=0
checks=0
problem() {
  echo "check-ci-requirements: $*" >&2
  problems=$((problems + 1))
}
missing() {
  echo "check-ci-requirements: ERROR: $* (cannot check, failing closed)" >&2
  exit 2
}

# Prints the logical, comment-free requirement entries of a file as "<line>:<entry>" and the
# findings as "ERR <line>: <message>". Continuation lines (trailing backslash) are joined.
requirement_entries() {
  awk '
    function bad(msg) { printf "ERR %d: %s\n", start, msg }
    function entry(e,    n, t, i, name, seen_hash, ok, h) {
      sub(/^[[:space:]]+/, "", e); sub(/[[:space:]]+$/, "", e)
      if (e == "") return
      if (e ~ /^-/) { bad("option line not allowed (index/-e/-r/-c/find-links): " e); return }
      if (e ~ /:\/\// || e ~ /(^|[[:space:]])@[[:space:]]/) { bad("URL or direct reference not allowed: " e); return }
      n = split(e, t, /[[:space:]]+/)
      name = t[1]
      if (name !~ /^[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9,._-]+\])?==[0-9][A-Za-z0-9.!+_-]*$/) {
        bad("not a pinned \"name==version\" requirement: " e); return
      }
      seen_hash = 0
      for (i = 2; i <= n; i++) {
        if (t[i] ~ /^--hash=/) {
          h = t[i]; sub(/^--hash=/, "", h)
          if (h !~ /^sha256:[0-9a-f]+$/ || length(h) != 71) { bad("malformed hash (need sha256: and 64 lowercase hex digits): " name); return }
          seen_hash = 1
        } else if (seen_hash) {
          bad("unexpected token after the hashes: " t[i]); return
        }
      }
      if (!seen_hash) { bad("no --hash=sha256:<digest> for " name); return }
      printf "PIN %d:%s\n", start, name
    }
    {
      line = $0
      if (buf == "") start = NR
      if (line ~ /^[[:space:]]*#/ && buf == "") next
      cont = (line ~ /\\[[:space:]]*$/)
      sub(/\\[[:space:]]*$/, "", line)
      buf = buf " " line
      if (cont) next
      entry(buf); buf = ""
    }
    END { if (buf != "") { bad("file ends in a line continuation"); } }
  ' <"$1"
}

# Normalised "name==version" of the PIN lines (lowercase, runs of -_. become -).
normalized_pins() {
  sed -n 's/^PIN [0-9]*://p' | awk '{ split($0, a, "=="); n = tolower(a[1]); gsub(/[-_.]+/, "-", n); print n "==" a[2] }'
}

##############################################################################
# 1. pip install -r in workflows, actions and CI scripts
##############################################################################
# Prints "<file>:<line>: <message>" for every "pip install -r" command that lacks a required flag.
# A command continues on the next line after a trailing backslash, or when the next line starts with
# an option (a YAML folded scalar, "run: >", has no backslashes).
pip_commands() {
  awk -v file="$1" '
    BEGIN {
      # "pip", "pip3", "python -m pip", "python -mpip", "uv pip", a quoted path ending in pip: then any
      # global options (--isolated, -q, --cache-dir X ...), then the word "install".
      pip_head = "(^|[^A-Za-z0-9_.-]|-m)pip[0-9.]*[\"\047]?[[:space:]]+([^|;&]*[[:space:]])?install([[:space:]]|$)"
      # Options of pip (and "uv pip") that take a value: see pip_scan() below.
      pip_value_opts = " --log --proxy --retries --timeout --exists-action --trusted-host --cert --client-cert --cache-dir --use-feature --use-deprecated --python --keyring-provider --requirement --constraint --editable --target --platform --python-version --implementation --abi --root --prefix --src --upgrade-strategy --install-option --global-option --no-binary --only-binary --progress-bar --index-url --extra-index-url --find-links --root-user-action --report --config-settings --config-setting --group --build-constraint --uploaded-prior-to --index --default-index --index-strategy --resolution --prerelease --python-platform --override --link-mode --reinstall-package --upgrade-package --refresh-package --no-binary-package --only-binary-package --exclude-newer --directory --project --color --config-file --allow-insecure-host --extra "
    }
    # pip_scan(seg): seg starts at the pip word of ONE pip command. Sets pip_req (1 when a requirements
    # file is installed: -r FILE, -rFILE, bundled short flags such as -qr, --requirement[=FILE] or ANY
    # abbreviation of it that pip accepts), pip_hashes (1 only for a standalone --require-hashes token)
    # and pip_binary (1 only for a standalone --only-binary=:all: / --only-binary :all:). A flag that
    # directly follows an option that consumes a value is the VALUE of that option (pip install -r r.txt
    # --log --require-hashes logs to a file named "--require-hashes"; hashing stays off), so it does not count.
    # Fail closed: an abbreviation of any value option swallows the next word, even if pip would reject
    # it as ambiguous. NOT handled: pip configuration files and PIP_* environment variables.
    # KEEP IN SYNC with pip_scan() in .github/scripts/check-workflow-downloads.sh.
    function pip_takes_value(name,    n, w, k) {
      if (index(" --pre --upgrade --reinstall --refresh ", " " name " ")) return 0
      if (length(name) < 3) return 0
      n = split(pip_value_opts, w, " ")
      for (k = 1; k <= n; k++) if (index(w[k], name) == 1) return 1
      return 0
    }
    function pip_scan(seg,    n, t, i, j, tok, name, ch, eq, seen, consumed) {
      pip_req = 0; pip_hashes = 0; pip_binary = 0
      seen = 0; consumed = 0
      n = split(seg, t, /[[:space:]]+/)
      for (i = 1; i <= n; i++) {
        tok = t[i]
        if (tok == "") continue
        if (!seen) { if (tok == "install") seen = 1; continue }
        if (consumed) {
          if (consumed == 2 && tok == ":all:") pip_binary = 1
          consumed = 0
          continue
        }
        if (tok == "--require-hashes") { pip_hashes = 1; continue }
        if (tok == "--only-binary=:all:") { pip_binary = 1; continue }
        if (tok == "--only-binary") { consumed = 2; continue }
        if (substr(tok, 1, 2) == "--") {
          eq = index(tok, "=")
          name = (eq ? substr(tok, 1, eq - 1) : tok)
          if (length(name) >= 3 && index("--requirement", name) == 1) {
            pip_req = 1
            if (!eq) consumed = 1
          } else if (!eq && pip_takes_value(name)) consumed = 1
        } else if (substr(tok, 1, 1) == "-") {
          for (j = 2; j <= length(tok); j++) {
            ch = substr(tok, j, 1)
            if (ch !~ /[A-Za-z]/) break
            if (ch ~ /[rcetifCp]/) {
              if (ch == "r") pip_req = 1
              if (j == length(tok)) consumed = 1
              break
            }
          }
        }
      }
    }
    # check(t, lineno): every pip command of the joined text t that installs a requirements file must
    # carry --require-hashes and --only-binary=:all: as real, standalone options.
    function check(t, lineno,    rest, seg) {
      rest = t
      while (match(rest, pip_head)) {
        seg = substr(rest, RSTART)
        rest = substr(rest, RSTART + RLENGTH)
        sub(/[|;&].*$/, "", seg)
        pip_scan(seg)
        if (pip_req) {
          if (!pip_hashes) printf "%s:%d: requirements-file install without --require-hashes:%s\n", file, lineno, seg
          if (!pip_binary) printf "%s:%d: requirements-file install without --only-binary=:all::%s\n", file, lineno, seg
        }
      }
    }
    {
      line = $0
      if (line ~ /^[[:space:]]*#/) next
      sub(/[[:space:]]#.*$/, "", line)
      trimmed = line; sub(/^[[:space:]]+/, "", trimmed)
      if (trimmed == "") next
      if (buf != "" && (prev_cont || trimmed ~ /^-[^[:space:]-]/ || trimmed ~ /^--[^[:space:]]/)) {
        join = 1
      } else {
        if (buf != "") check(buf, start)
        buf = ""; start = NR; join = 0
      }
      prev_cont = (trimmed ~ /\\[[:space:]]*$/)
      sub(/\\[[:space:]]*$/, "", trimmed)
      buf = buf " " trimmed
    }
    END { if (buf != "") check(buf, start) }
  ' <"$1"
}

check_pip_commands() {
  local f out
  while IFS= read -r f; do
    [[ -n "$f" ]] || continue
    checks=$((checks + 1))
    out="$(pip_commands "$f")" || missing "could not scan ${f}"
    if [[ -n "$out" ]]; then
      while IFS= read -r line; do
        problem "${line#"${root}/"}"
      done <<<"$out"
    fi
  done <<<"$1"
}

[[ -d "${root}/.github" ]] || missing "${root}/.github does not exist"
pip_files="$(
  find "${root}/.github" \( -type f -o -type l \) \
    \( -name '*.yml' -o -name '*.yaml' -o -path "${root}/.github/scripts/*.sh" \) \
    -not -path "${root}/.github/scripts/tests/test-check-ci-requirements.sh" \
    -not -path "${root}/.github/scripts/check-ci-requirements.sh" \
    -not -path "${root}/.github/scripts/check-workflow-downloads.sh"
)" || missing "could not list the workflow files"
[[ -n "$pip_files" ]] || missing "no workflow files found below ${root}/.github"
check_pip_commands "$pip_files"

##############################################################################
# 2. hashed requirements files
##############################################################################
check_requirements_file() {
  local rel="$1" out
  [[ -f "${root}/${rel}" && -r "${root}/${rel}" ]] || missing "${rel} is missing or unreadable"
  checks=$((checks + 1))
  out="$(requirement_entries "${root}/${rel}")" || missing "could not read ${rel}"
  if grep -q '^PIN ' <<<"$out"; then :; else problem "${rel}: no requirements found"; fi
  while IFS= read -r line; do
    case "$line" in
      "ERR "*) problem "${rel}:${line#ERR }" ;;
    esac
  done <<<"$out"
}
check_requirements_file "$wait_txt"

##############################################################################
# 3. the top-level pins of the .in file
##############################################################################
# pinned_in <rel>: prints the "name==version" lines of an .in file (comments dropped).
pinned_in() {
  [[ -f "${root}/$1" && -r "${root}/$1" ]] || missing "$1 is missing or unreadable"
  grep -vE '^[[:space:]]*(#|$)' "${root}/$1" | sed 's/[[:space:]]*$//' || true
}
check_in_file() {
  local rel="$1" line pins
  pins="$(pinned_in "$rel")" || exit 2
  while IFS= read -r line; do
    [[ -n "$line" ]] || continue
    if [[ ! "$line" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*==[0-9][A-Za-z0-9.!+_-]*$ ]]; then
      problem "${rel}: top-level requirement is not pinned as name==version: ${line}"
    fi
  done <<<"$pins"
}
check_in_file "$wait_in"

##############################################################################
# 4. .in pins are present, with the same version, in the matching .txt
##############################################################################
check_in_vs_txt() {
  local in_rel="$1" txt_rel="$2" txt_pins in_pins line want have
  checks=$((checks + 1))
  txt_pins="$(requirement_entries "${root}/${txt_rel}" | normalized_pins)" || exit 2
  in_pins="$(pinned_in "$in_rel")" || exit 2
  while IFS= read -r line; do
    [[ -n "$line" ]] || continue
    want="$(printf '%s\n' "$line" | awk '{ split($0, a, "=="); n = tolower(a[1]); gsub(/[-_.]+/, "-", n); print n "==" a[2] }')"
    if ! grep -qxF -- "$want" <<<"$txt_pins"; then
      have="$(grep -F -- "${want%%==*}==" <<<"$txt_pins" | head -n 1 || true)"
      problem "${txt_rel}: ${line} from ${in_rel} is not pinned the same way (found: ${have:-nothing})"
    fi
  done <<<"$in_pins"
}
check_in_vs_txt "$wait_in" "$wait_txt"

if ((problems > 0)); then
  echo "check-ci-requirements: FAILED (${problems} finding(s))" >&2
  exit 1
fi
echo "check-ci-requirements: OK (${checks} checks)"
