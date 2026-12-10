#!/usr/bin/env bash

##############################################################################
# Install a pinned CI tool (k3d or kubectl) from its fixed-version release
# URL after verifying the SHA-256 digest committed in .github/ci-tools/pins.env.
# The binary is executed (--version) only after the digest check has passed.
#
# Usage:
#   install-ci-tool.sh <k3d|kubectl> --bin-dir <dir> [--pins <file>] [--no-platform-check]
#
# --no-platform-check exists only so the digests can be checked on a developer
# machine; the downloaded linux/amd64 binary is then not executed.
##############################################################################

set -o nounset
set -o errexit
set -E
set -o pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
pins="${script_dir}/../ci-tools/pins.env"
bin_dir=""
tool=""
platform_check=true

die() {
  echo "install-ci-tool: ERROR: $*" >&2
  exit 1
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --bin-dir) bin_dir="${2:-}"; shift 2 ;;
    --pins) pins="${2:-}"; shift 2 ;;
    --no-platform-check) platform_check=false; shift ;;
    -*) die "unknown argument: $1" ;;
    *) [[ -z "$tool" ]] || die "only one tool can be given"; tool="$1"; shift ;;
  esac
done

[[ -n "$tool" ]] || die "usage: install-ci-tool.sh <k3d|kubectl> --bin-dir <dir>"
[[ -n "$bin_dir" ]] || die "--bin-dir is required"
[[ -f "$pins" ]] || die "pins file not found: ${pins}"

if [[ "$platform_check" == true ]]; then
  [[ "$(uname -s)" == "Linux" && "$(uname -m)" == "x86_64" ]] \
    || die "only linux/amd64 runners are supported, got $(uname -s)/$(uname -m)"
fi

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

case "$tool" in
  k3d)
    version="$(pin K3D_VERSION)"
    sha256="$(pin K3D_LINUX_AMD64_SHA256)"
    url="https://github.com/k3d-io/k3d/releases/download/${version}/k3d-linux-amd64"
    ;;
  kubectl)
    version="$(pin KUBECTL_VERSION)"
    sha256="$(pin KUBECTL_LINUX_AMD64_SHA256)"
    url="https://dl.k8s.io/release/${version}/bin/linux/amd64/kubectl"
    ;;
  *) die "unsupported tool: ${tool}" ;;
esac

# Reject anything that could change the URL structure.
[[ "$version" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "invalid ${tool} version: ${version}"

mkdir -p -- "$bin_dir"
"${script_dir}/download-verified.sh" --url "$url" --sha256 "$sha256" --output "${bin_dir}/${tool}"

if [[ "$platform_check" == true ]]; then
  # Safe to execute now: the digest has been verified.
  case "$tool" in
    k3d)
      reported="$("${bin_dir}/k3d" version | awk '/^k3d version/ {print $3}')"
      [[ "$reported" == "$version" ]] || die "k3d reports version ${reported}, expected ${version}"
      ;;
    kubectl)
      "${bin_dir}/kubectl" version --client
      ;;
  esac
fi
echo "install-ci-tool: ${tool} ${version} installed in ${bin_dir}"
