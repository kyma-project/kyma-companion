#!/usr/bin/env bash

##############################################################################
# Install a pinned CI tool (k3d or kubectl) from its fixed-version release
# URL after verifying the SHA-256 digest committed in .github/ci-tools/pins.env.
# The binary is executed (--version) only after the digest check has passed.
#
# Usage:
#   install-ci-tool.sh <k3d|kubectl> --bin-dir <dir> [--pins <file>] [--no-platform-check]
#
# The bin directory may only hold k3d and kubectl regular files (see below); anything else makes the
# script fail before it downloads or installs anything.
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

# The bin directory is put on PATH AHEAD of the system directories, so it must contain nothing but
# the tools this script manages. A pre-existing directory (a stale or planted runner temp dir) is
# only accepted if every entry is a regular file named k3d or kubectl; the one that is NOT being
# installed now must also still match its pinned digest, because it stays in the directory.
if [[ -L "$bin_dir" ]]; then
  die "refusing to use a symlink as the bin directory: ${bin_dir}"
fi
if [[ -e "$bin_dir" ]]; then
  [[ -d "$bin_dir" ]] || die "bin directory exists and is not a directory: ${bin_dir}"
  if command -v sha256sum >/dev/null 2>&1; then
    hash_cmd=(sha256sum)
  elif command -v shasum >/dev/null 2>&1; then
    hash_cmd=(shasum -a 256)
  else
    die "neither sha256sum nor shasum is available"
  fi
  entries="$(find "$bin_dir" -mindepth 1 -maxdepth 1 -print)" || die "cannot list ${bin_dir}"
  while IFS= read -r entry; do
    [[ -n "$entry" ]] || continue
    name="${entry##*/}"
    case "$name" in
      k3d | kubectl) ;;
      *) die "unexpected entry in ${bin_dir}: ${name} (only k3d and kubectl are allowed there)" ;;
    esac
    if [[ -L "$entry" || ! -f "$entry" ]]; then
      die "unexpected entry in ${bin_dir}: ${name} is not a regular file"
    fi
    if [[ "$name" != "$tool" ]]; then
      case "$name" in
        k3d) other_pin="$(pin K3D_LINUX_AMD64_SHA256)" ;;
        *) other_pin="$(pin KUBECTL_LINUX_AMD64_SHA256)" ;;
      esac
      other_pin="$(printf '%s' "$other_pin" | tr 'A-F' 'a-f')"
      other_actual="$("${hash_cmd[@]}" "$entry" | awk '{print $1}')"
      [[ "$other_actual" == "$other_pin" ]] \
        || die "${entry} does not match its pinned SHA-256 (expected ${other_pin}, got ${other_actual})"
    fi
  done <<<"$entries"
fi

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
