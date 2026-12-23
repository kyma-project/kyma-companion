#!/usr/bin/env bash
# Regenerates uv.lock to match pyproject.toml.
set -euo pipefail

uv lock
