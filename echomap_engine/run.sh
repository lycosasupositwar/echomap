#!/bin/sh
set -eu

SRC_DIR="/opt/echomap/custom_components/echomap"
DEST_PARENT="/config/custom_components"
DEST_DIR="${DEST_PARENT}/echomap"

if [ -d "${SRC_DIR}" ]; then
  echo "[EchoMap] Synchronizing custom_components/echomap to ${DEST_DIR}..."
  mkdir -p "${DEST_PARENT}"
  rm -rf "${DEST_DIR}"
  cp -a "${SRC_DIR}" "${DEST_DIR}"
  echo "[EchoMap] Integration synchronized successfully."
else
  echo "[EchoMap] No bundled integration found at ${SRC_DIR}; skipping sync."
fi

exec python3 /app/engine.py
