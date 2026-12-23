#!/usr/bin/env bash
# Fails if uv.lock is out of sync with pyproject.toml. Run lock-fix to regenerate.
set -euo pipefail

uv lock --check
