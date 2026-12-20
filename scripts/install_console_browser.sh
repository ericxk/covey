#!/usr/bin/env bash
# Install the browser the Bridge drives the Feishu developer console with (docs/feishu-app.md 自动补齐飞书应用):
# a Python venv with Playwright and its Chromium, under the data root, then one headless start to prove it runs.
#
#   install_console_browser.sh [--venv DIR]
#
# DIR defaults to <data home>/proxy-web/venv (the acceptance page's interpreter too; an existing one is reused).
# Chromium goes to PLAYWRIGHT_BROWSERS_PATH (default ~/.cache/ms-playwright). Installing Chromium's system
# libraries needs root (python -m playwright install-deps chromium); without them the start fails and says which.
# Prints the interpreter's path last; set COVEY_PLAYWRIGHT_PYTHON to it when DIR is not the default.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PLAYWRIGHT_VERSION="1.56.0"
VENV=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --venv) VENV="${2:-}"; shift 2 ;;
    -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
[ -n "$VENV" ] || VENV="$(python3 -B "$ROOT/bin/covey_paths.py" proxy-web)/venv"
PY="$VENV/bin/python"
if [ ! -x "$PY" ]; then
  mkdir -p "$(dirname "$VENV")"
  python3 -m venv "$VENV"
fi
LOCAL_PIP_CACHE=""
LOCAL_TMP_DIR=""
if _LOCAL_OUT="$(python3 -B -I - "$ROOT" "$VENV" <<'PYLOCAL' 2>/dev/null
import os
from pathlib import Path
import sys

root, venv = Path(sys.argv[1]), Path(sys.argv[2])
sys.path.insert(0, str(root))
from covey.core import local_paths, paths

data_home = paths.data_home_for(venv.parent) or venv.parent
pip_dir = local_paths.prepare_local_dir(local_paths.core_cache_dir(data_home, "pip-cache", probe_write=False))
tmp_dir = local_paths.prepare_local_dir(local_paths.deploy_tmp(data_home, f"install-console-browser-{os.getpid()}", probe_write=False))
print(f"{pip_dir}\t{tmp_dir}")
PYLOCAL
)"; then
  IFS=$'\t' read -r LOCAL_PIP_CACHE LOCAL_TMP_DIR <<< "$_LOCAL_OUT"
fi
cleanup_local_tmp() {
  if [ -n "$LOCAL_TMP_DIR" ] && [ -d "$LOCAL_TMP_DIR" ]; then
    rm -rf "$LOCAL_TMP_DIR" >/dev/null 2>&1 || true
    if [ -z "${COVEY_TMPDIR:-}" ] && [ -z "${LARK_BRIDGE_TMPDIR:-}" ]; then
      local parent grandparent
      parent="$(dirname "$LOCAL_TMP_DIR")"
      grandparent="$(basename "$(dirname "$parent")")"
      if [ "$grandparent" = "deploy-tmp" ]; then
        rmdir "$parent" >/dev/null 2>&1 || true
      fi
    fi
  fi
}
trap cleanup_local_tmp EXIT
if [ -n "$LOCAL_TMP_DIR" ]; then
  export TMPDIR="$LOCAL_TMP_DIR" TMP="$LOCAL_TMP_DIR" TEMP="$LOCAL_TMP_DIR"
fi
PIP_CACHE_TARGET="${LOCAL_PIP_CACHE:-$(dirname "$VENV")/pip-cache}"
if ! "$PY" -c 'import playwright' >/dev/null 2>&1; then
  PIP_CACHE_DIR="$PIP_CACHE_TARGET" "$PY" -m pip install --quiet "playwright==$PLAYWRIGHT_VERSION"
fi
"$PY" -m playwright install chromium
"$PY" - <<'PYCODE'
import sys
from playwright.sync_api import sync_playwright

try:
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        browser.new_page().goto("about:blank")
        browser.close()
except Exception as exc:  # noqa: BLE001 - said in one line
    print(f"Chromium does not start: {' '.join(str(exc).split())[:600]}", file=sys.stderr)
    print("Missing system libraries are installed (as root) by: python -m playwright install-deps chromium",
          file=sys.stderr)
    sys.exit(1)
PYCODE
echo "$PY"
