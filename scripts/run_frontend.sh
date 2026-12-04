#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
FRONTEND_DIR="${SCRIPT_DIR}/frontend"

cd "${FRONTEND_DIR}"

# Reinstall dependencies if missing OR if node_modules was copied from another OS/architecture (e.g. Windows)
if [ ! -x "node_modules/.bin/vite" ] || \
   [ ! -x "node_modules/.bin/esbuild" ] || \
   ! ./node_modules/.bin/esbuild --version >/dev/null 2>&1 || \
   ! node -e "import('rollup')" >/dev/null 2>&1; then
  echo "Installing Raspberry Pi OS frontend dependencies..."
  if [ -f "package-lock.json" ]; then
    npm ci --no-audit --no-fund || npm install --no-audit --no-fund
  else
    npm install --no-audit --no-fund
  fi
fi

# Build production assets if missing or out of date relative to source files
if [ ! -f "dist/index.html" ] || \
   [ -n "$(find src public index.html package.json vite.config.ts -newer dist/index.html 2>/dev/null | head -n 1)" ]; then
  echo "Building frontend production bundle..."
  npm run build
fi

# Serve built frontend on port 5173
exec ./node_modules/.bin/vite preview --host 0.0.0.0 --port 5173 --strictPort
