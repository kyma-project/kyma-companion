#!/usr/bin/env bash

##############################################################################
# Install a pinned Helm chart from a digest-verified local archive.
#
# The chart archive is downloaded from its fixed-version release URL with
# download-verified.sh (SHA-256 from .github/ci-tools/pins.env) and only then
# handed to "helm install". The chart is NOT resolved through a chart repository
# index ("helm repo add" / "helm install <repo>/<chart>"), which could serve
# different content at any time. If the download fails, the digest is missing or
# does not match, helm is never called to install anything.
#
# Usage:
#   install-helm-chart.sh <chart> --release <name> --namespace <ns> [--pins <file>] [-- <extra helm install args>...]
#
# Supported charts: redis-stack
#
# Extra arguments after "--" are passed to "helm install" unchanged (for example
# --wait --set auth.enabled=false). The namespace must already exist.
##############################################################################

set -o nounset
set -o errexit
set -E
set -o pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
pins="${script_dir}/../ci-tools/pins.env"
chart=""
release=""
namespace=""
helm_args=()

die() {
  echo "install-helm-chart: ERROR: $*" >&2
  exit 1
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --release) release="${2:-}"; shift 2 ;;
    --namespace) namespace="${2:-}"; shift 2 ;;
    --pins) pins="${2:-}"; shift 2 ;;
    --)
      shift
      helm_args=("$@")
      break
      ;;
    -*) die "unknown argument: $1" ;;
    *) [[ -z "$chart" ]] || die "only one chart can be given"; chart="$1"; shift ;;
  esac
done

[[ -n "$chart" ]] || die "usage: install-helm-chart.sh <chart> --release <name> --namespace <ns> [-- <helm args>...]"
[[ -n "$release" ]] || die "--release is required"
[[ -n "$namespace" ]] || die "--namespace is required"
[[ -f "$pins" ]] || die "pins file not found: ${pins}"

# Read KEY=value from the pins file without sourcing it. The key must appear
# exactly once: a duplicate later in the file must not silently override a pin.
pin() {
  local key="$1" value count
  count="$(grep -c "^${key}=" "$pins" || true)"
  [[ "$count" == "1" ]] || die "${key} must be set exactly once in ${pins} (found ${count})"
  value="$(sed -n "s/^${key}=//p" "$pins")"
  [[ -n "$value" ]] || die "${key} is not set in ${pins}"
  printf '%s' "$value"
}

case "$chart" in
  redis-stack)
    version="$(pin REDIS_STACK_CHART_VERSION)"
    sha256="$(pin REDIS_STACK_CHART_SHA256)"
    # Reject anything that could change the URL structure.
    [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "invalid ${chart} chart version: ${version}"
    url="https://github.com/redis-stack/helm-redis-stack/releases/download/redis-stack-${version}/redis-stack-${version}.tgz"
    ;;
  *) die "unsupported chart: ${chart}" ;;
esac

command -v helm >/dev/null 2>&1 || die "helm is not installed"

work_dir="$(mktemp -d)"
trap 'rm -rf -- "$work_dir"' EXIT
archive="${work_dir}/${chart}-${version}.tgz"

# Verification happens here, before the archive is handed to helm. A failure exits this script
# (errexit), so "helm install" below is never reached.
"${script_dir}/download-verified.sh" --url "$url" --sha256 "$sha256" --output "$archive" --mode 0644

# The archive path is spelled out as a ".tgz" file on purpose: the workflow guard accepts "helm install"
# only for a local archive.
helm install "$release" "${work_dir}/${chart}-${version}.tgz" --namespace "$namespace" ${helm_args[@]+"${helm_args[@]}"}
echo "install-helm-chart: ${chart} ${version} installed as ${release} in ${namespace}"
