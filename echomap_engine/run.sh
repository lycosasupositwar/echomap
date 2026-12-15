#!/usr/bin/env bash
set -euo pipefail

SRC_DIR="/opt/echomap/custom_components/echomap"
DEST_PARENT="/config/custom_components"
DEST_DIR="${DEST_PARENT}/echomap"

echo "[EchoMap] Synchronizing custom_components/echomap to ${DEST_DIR}..."
mkdir -p "${DEST_PARENT}"
rm -rf "${DEST_DIR}"
cp -a "${SRC_DIR}" "${DEST_DIR}"
echo "[EchoMap] Integration synchronized successfully."

exec python3 /app/engine.py
