#!/usr/bin/env bash
# lock-requirements.sh — generate a pinned target lockfile for Docker builds.
#
# The Dockerfile installs from the target lockfile when it exists (see the
# `COPY requirements*` step) and falls back to requirements.txt otherwise.
# A lock pins every transitive dependency, so pip does no resolver
# backtracking and downloads exactly one version of each wheel. On a slow
# link that is the difference between minutes and an hour.
#
# The lock is platform-specific: compile it for the image's platform, not the
# host's. Defaults to linux/amd64 (the usual Docker target).
#
# USAGE
#   scripts/lock-requirements.sh                 # linux/amd64
#   scripts/lock-requirements.sh linux/arm64     # arm64 images
#
# Requires uv: https://docs.astral.sh/uv/getting-started/installation/
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"

PLATFORM="linux/amd64"
for arg in "$@"; do
    case "${arg}" in
        linux/amd64|linux/arm64) PLATFORM="${arg}" ;;
        -h|--help)
            echo "Usage: scripts/lock-requirements.sh [linux/amd64|linux/arm64]"
            exit 0
            ;;
        *)
            echo "Unknown argument: ${arg}" >&2
            echo "Usage: scripts/lock-requirements.sh [linux/amd64|linux/arm64]" >&2
            exit 1
            ;;
    esac
done

case "${PLATFORM}" in
    linux/amd64) UV_PLATFORM="x86_64-unknown-linux-gnu" ;;
    linux/arm64) UV_PLATFORM="aarch64-unknown-linux-gnu" ;;
esac

if ! command -v uv >/dev/null 2>&1; then
    echo "uv not found. Install it first:" >&2
    echo "  https://docs.astral.sh/uv/getting-started/installation/" >&2
    exit 1
fi

LOCK="requirements.docker-linux-${PLATFORM#linux/}-py314.lock"
echo ">> compiling ${LOCK} for ${PLATFORM} (${UV_PLATFORM}, Python 3.14)"
uv pip compile requirements.txt \
    --python-platform "${UV_PLATFORM}" \
    --python-version 3.14 \
    --generate-hashes \
    --output-file "${LOCK}"

echo ">> wrote ${LOCK}"
echo "   Docker will use it automatically on the next build."
