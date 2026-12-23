#!/usr/bin/env bash

##############################################################################
# Offline negative tests for the REAL install-helm-chart.sh. They guard against
# changes that silently drop verification of the Helm chart archive:
#
#   - a pins copy with ONE digest character changed (last, first), a missing or
#     malformed digest, a duplicated pin key or a non-fixed version must fail
#     BEFORE helm is called to install anything: a stub "helm" on PATH records
#     every call, and the log must not exist after a failed run;
#   - no run may ever call "helm repo ..." (the mutable chart index), and the
#     chart handed to "helm install" is the verified local archive;
#   - the download URL is the fixed-version URL derived from the pins.
#
# The network is replaced by a stub "curl" on PATH (it serves a local fixture
# and records its arguments). No production test hooks are used. The scripts are
# run from the directory this test lives in, so a mutated copy of the whole
# .github tree can be tested by running its copy of this file.
#
# Usage: .github/scripts/tests/test-install-helm-chart.sh
##############################################################################

set -o nounset
set -o errexit
set -E
set -o pipefail

tests_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
scripts="$(cd -- "${tests_dir}/.." && pwd)"
real_pins="${scripts}/../ci-tools/pins.env"
install_chart="${scripts}/install-helm-chart.sh"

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
flip_last() {
  local d="$1" last
  last="${d: -1}"
  if [[ "$last" == "0" ]]; then last="1"; else last="0"; fi
  printf '%s%s' "${d%?}" "$last"
}

##############################################################################
echo "install-helm-chart.sh (stub curl and helm on PATH):"

stub_dir="${work}/stub"
mkdir -p "$stub_dir"
# Stub curl: records its arguments (one per line) and serves $FIXTURE at --output.
cat >"${stub_dir}/curl" <<'EOF2'
#!/bin/sh
printf '%s\n' "$@" >"$CURL_ARGS_LOG"
out=""
prev=""
for a in "$@"; do
  if [ "$prev" = "--output" ] || [ "$prev" = "-o" ]; then out="$a"; fi
  prev="$a"
done
cp "$FIXTURE" "$out"
EOF2
# Stub helm: records every call, one line per call. For "install" it also records the digest of the
# archive it was given, so the test can prove that a verified file reached helm.
cat >"${stub_dir}/helm" <<'EOF2'
#!/bin/sh
{
  printf 'helm'
  for a in "$@"; do printf ' %s' "$a"; done
  printf '\n'
} >>"$HELM_LOG"
if [ "$1" = "install" ]; then
  [ -f "$3" ] || { echo "stub helm: chart archive $3 is not a file" >&2; exit 1; }
  if command -v sha256sum >/dev/null 2>&1; then sum="$(sha256sum "$3")"; else sum="$(shasum -a 256 "$3")"; fi
  echo "archive-sha256 ${sum%% *}" >>"$HELM_LOG"
fi
EOF2
chmod +x "${stub_dir}/curl" "${stub_dir}/helm"

fixture="${work}/fixture-chart.tgz"
printf 'not a real chart, only bytes with a known digest\n' >"$fixture"
fixture_digest="$(sha256_of "$fixture")"
export FIXTURE="$fixture"
export CURL_ARGS_LOG="${work}/curl-args.log"
export HELM_LOG="${work}/helm.log"
# The script's temp dir must be removed on every path: point TMPDIR at a directory we can inspect.
tmp_root="${work}/tmp-root"
mkdir -p "$tmp_root"

chart_version="$(sed -n 's/^REDIS_STACK_CHART_VERSION=//p' "$real_pins")"
pins_good="${work}/pins-good.env"
sed "s/^REDIS_STACK_CHART_SHA256=.*/REDIS_STACK_CHART_SHA256=${fixture_digest}/" "$real_pins" >"$pins_good"

run_chart() { TMPDIR="$tmp_root" PATH="${stub_dir}:${PATH}" "$install_chart" "$@"; }
reset_logs() { rm -f "$CURL_ARGS_LOG" "$HELM_LOG"; }

# The pin in the repository itself must be well-formed (the real digest is not checked offline).
real_digest="$(sed -n 's/^REDIS_STACK_CHART_SHA256=//p' "$real_pins")"
if [[ "$real_digest" =~ ^[0-9a-f]{64}$ ]]; then echo "  ok   committed chart digest is 64 lowercase hex characters"; else echo "  FAIL committed chart digest is malformed: ${real_digest}"; failures=$((failures + 1)); fi
if [[ "$chart_version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then echo "  ok   committed chart version is a fixed X.Y.Z"; else echo "  FAIL committed chart version is not a fixed X.Y.Z: ${chart_version}"; failures=$((failures + 1)); fi

reset_logs
check "positive control: matching digest installs the chart" 0 \
  run_chart redis-stack --release redis-stack --namespace redis --pins "$pins_good" -- --wait --set auth.enabled=false
assert_present "positive control: helm install was called" "$HELM_LOG" # ci-guard-allow: test text only, helm here is a recording stub and never installs anything
assert_equal "helm saw exactly one install call and no other helm call" "$(grep -c '^helm ' "$HELM_LOG")" "1" # ci-guard-allow: test text only, helm here is a recording stub and never installs anything
install_line="$(grep '^helm install ' "$HELM_LOG" || true)" # ci-guard-allow: test text only, helm here is a recording stub and never installs anything
case "$install_line" in
  "helm install redis-stack "*"/redis-stack-${chart_version}.tgz --namespace redis --wait --set auth.enabled=false") echo "  ok   helm install <release> <verified archive> --namespace redis --wait --set auth.enabled=false" ;; # ci-guard-allow: test text only, helm here is a recording stub and never installs anything
  *) echo "  FAIL unexpected helm call: ${install_line}"; failures=$((failures + 1)) ;;
esac
assert_equal "helm received the verified bytes" "$(sed -n 's/^archive-sha256 //p' "$HELM_LOG")" "$fixture_digest"
assert_equal "no helm repo call was made" "$(grep -c '^helm repo' "$HELM_LOG" || true)" "0" # ci-guard-allow: test text only, helm here is a recording stub and never installs anything
assert_equal "temp directory is removed after success" "$(ls -A "$tmp_root")" ""
assert_equal "curl is called with -q first (ignores ~/.curlrc)" "$(head -n 1 "$CURL_ARGS_LOG")" "-q"
assert_equal "download URL is the fixed-version release URL" "$(tail -n 1 "$CURL_ARGS_LOG")" \
  "https://github.com/redis-stack/helm-redis-stack/releases/download/redis-stack-${chart_version}/redis-stack-${chart_version}.tgz"
assert_equal "curl: -- directly precedes the URL" "$(tail -n 2 "$CURL_ARGS_LOG" | head -n 1)" "--"
for opt in --proto --proto-redir; do
  if grep -x -A1 -- "$opt" "$CURL_ARGS_LOG" | grep -x -- '=https' >/dev/null; then echo "  ok   curl has ${opt} =https"; else echo "  FAIL curl lacks ${opt} =https"; failures=$((failures + 1)); fi
done

# --- digest mismatch: helm must never be called ----------------------------------------------
pins_flip_last="${work}/pins-flip-last.env"
sed "s/^REDIS_STACK_CHART_SHA256=.*/REDIS_STACK_CHART_SHA256=$(flip_last "$fixture_digest")/" "$real_pins" >"$pins_flip_last"
pins_flip_first="${work}/pins-flip-first.env"
first="${fixture_digest:0:1}"
if [[ "$first" == "0" ]]; then first="1"; else first="0"; fi
sed "s/^REDIS_STACK_CHART_SHA256=.*/REDIS_STACK_CHART_SHA256=${first}${fixture_digest:1}/" "$real_pins" >"$pins_flip_first"

reset_logs
check "digest, last character changed: exit 4" 4 run_chart redis-stack --release r --namespace redis --pins "$pins_flip_last" -- --wait
assert_absent "last character changed: helm was never called" "$HELM_LOG"
assert_equal "last character changed: temp directory removed" "$(ls -A "$tmp_root")" ""
cp "${work}/out.log" "${work}/mismatch.log"
check "mismatch message names both digests" 0 grep -q "expected $(flip_last "$fixture_digest"), got ${fixture_digest}" "${work}/mismatch.log"
reset_logs
check "digest, first character changed: exit 4" 4 run_chart redis-stack --release r --namespace redis --pins "$pins_flip_first"
assert_absent "first character changed: helm was never called" "$HELM_LOG"
reset_logs
check "the committed real digest does not match arbitrary bytes: exit 4" 4 run_chart redis-stack --release r --namespace redis
assert_absent "real pins, wrong bytes: helm was never called" "$HELM_LOG"

# --- missing or malformed pins: nothing is even downloaded -----------------------------------
pins_nodigest="${work}/pins-nodigest.env"
grep -v '^REDIS_STACK_CHART_SHA256=' "$real_pins" >"$pins_nodigest"
reset_logs
check "missing digest fails closed" 1 run_chart redis-stack --release r --namespace redis --pins "$pins_nodigest"
assert_absent "missing digest: nothing downloaded" "$CURL_ARGS_LOG"
assert_absent "missing digest: helm was never called" "$HELM_LOG"
pins_emptydigest="${work}/pins-emptydigest.env"
sed 's/^REDIS_STACK_CHART_SHA256=.*/REDIS_STACK_CHART_SHA256=/' "$real_pins" >"$pins_emptydigest"
check "empty digest fails closed" 1 run_chart redis-stack --release r --namespace redis --pins "$pins_emptydigest"
assert_absent "empty digest: nothing downloaded" "$CURL_ARGS_LOG"
pins_shortdigest="${work}/pins-shortdigest.env"
sed 's/^REDIS_STACK_CHART_SHA256=.*/REDIS_STACK_CHART_SHA256=abc123/' "$real_pins" >"$pins_shortdigest"
check "malformed digest fails closed (exit 2 from download-verified)" 2 run_chart redis-stack --release r --namespace redis --pins "$pins_shortdigest"
assert_absent "malformed digest: nothing downloaded" "$CURL_ARGS_LOG"
assert_absent "malformed digest: helm was never called" "$HELM_LOG"
pins_dup="${work}/pins-dup.env"
{ cat "$pins_good"; printf 'REDIS_STACK_CHART_SHA256=%s\n' "$fixture_digest"; } >"$pins_dup"
check "duplicate digest key fails closed" 1 run_chart redis-stack --release r --namespace redis --pins "$pins_dup"
assert_absent "duplicate digest key: nothing downloaded" "$CURL_ARGS_LOG"
pins_nover="${work}/pins-nover.env"
grep -v '^REDIS_STACK_CHART_VERSION=' "$pins_good" >"$pins_nover"
check "missing version fails closed" 1 run_chart redis-stack --release r --namespace redis --pins "$pins_nover"
assert_absent "missing version: nothing downloaded" "$CURL_ARGS_LOG"
for bad in 'latest' '0.4' 'v0.4.21' '0.4.21/../x' '0.4.21-rc1' '0.4.21 '; do
  pins_badver="${work}/pins-badver.env"
  sed "s|^REDIS_STACK_CHART_VERSION=.*|REDIS_STACK_CHART_VERSION=${bad}|" "$pins_good" >"$pins_badver"
  check "non-fixed version '${bad}' fails closed" 1 run_chart redis-stack --release r --namespace redis --pins "$pins_badver"
  assert_absent "version '${bad}': nothing downloaded" "$CURL_ARGS_LOG"
  assert_absent "version '${bad}': helm was never called" "$HELM_LOG"
done

# --- usage errors ----------------------------------------------------------------------------
check "unsupported chart is rejected" 1 run_chart other-chart --release r --namespace redis --pins "$pins_good"
check "missing --release is rejected" 1 run_chart redis-stack --namespace redis --pins "$pins_good"
check "missing --namespace is rejected" 1 run_chart redis-stack --release r --pins "$pins_good"
check "missing chart is rejected" 1 run_chart --release r --namespace redis --pins "$pins_good"
check "unknown option is rejected" 1 run_chart redis-stack --release r --namespace redis --pins "$pins_good" --repo https://example.com
assert_absent "usage errors: nothing downloaded" "$CURL_ARGS_LOG"
assert_absent "usage errors: helm was never called" "$HELM_LOG"

# --- extra helm arguments that would change which chart is installed are refused ------------
for bad_arg in --repo=https://evil.example/charts --version=9.9.9 --devel --dependency-update oci://ghcr.io/org/x https://evil.example/x.tgz ./other.tgz --keyring=/tmp/k; do # ci-guard-allow: test text only, helm here is a recording stub and never installs anything
  reset_logs
  check "extra argument '${bad_arg}' is refused" 1 run_chart redis-stack --release r --namespace redis --pins "$pins_good" -- --wait "$bad_arg"
  assert_absent "extra argument '${bad_arg}': nothing downloaded" "$CURL_ARGS_LOG"
  assert_absent "extra argument '${bad_arg}': helm was never called" "$HELM_LOG"
done
reset_logs
check "separate --repo value is refused" 1 run_chart redis-stack --release r --namespace redis --pins "$pins_good" -- --repo https://evil.example/charts
assert_absent "separate --repo value: helm was never called" "$HELM_LOG" # ci-guard-allow: test text only, helm here is a recording stub and never installs anything

# --- download failure: no install ------------------------------------------------------------
cat >"${work}/failing-curl" <<'EOF2'
#!/bin/sh
exit 22
EOF2
failcurl_dir="${work}/failcurl"
mkdir -p "$failcurl_dir"
cp "${work}/failing-curl" "${failcurl_dir}/curl"
chmod +x "${failcurl_dir}/curl"
reset_logs
check "download failure: exit 3" 3 env TMPDIR="$tmp_root" PATH="${failcurl_dir}:${stub_dir}:${PATH}" "$install_chart" redis-stack --release r --namespace redis --pins "$pins_good"
assert_absent "download failure: helm was never called" "$HELM_LOG"
assert_equal "download failure: temp directory removed" "$(ls -A "$tmp_root")" ""

# --- helm failure is propagated --------------------------------------------------------------
failhelm_dir="${work}/failhelm"
mkdir -p "$failhelm_dir"
printf '#!/bin/sh\nexit 1\n' >"${failhelm_dir}/helm"
chmod +x "${failhelm_dir}/helm"
check "a failing helm install fails the script" 1 env TMPDIR="$tmp_root" PATH="${failhelm_dir}:${stub_dir}:${PATH}" "$install_chart" redis-stack --release r --namespace redis --pins "$pins_good" # ci-guard-allow: test text only, helm here is a recording stub and never installs anything

echo
if [[ "$failures" -gt 0 ]]; then
  echo "FAILED: ${failures} check(s)."
  exit 1
fi
echo "All Helm chart installer tests passed."
