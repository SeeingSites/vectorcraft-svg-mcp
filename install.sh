#!/usr/bin/env bash
set -euo pipefail

# Idempotent, non-interactive auto-installer for vectorcraft-svg-mcp.
# Usage:
#   ./install.sh               # Human-readable output + writes .mcp.json + runs self-test
#   ./install.sh --json        # Machine-readable JSON on stdout (logs on stderr) for bots
#   ./install.sh --skip-test   # Skip MCP stdio self-test

JSON_MODE=0
SKIP_TEST=0
for arg in "$@"; do
  case "$arg" in
    --json) JSON_MODE=1 ;;
    --skip-test) SKIP_TEST=1 ;;
    -h|--help)
      echo "Usage: ./install.sh [--json] [--skip-test]" >&2
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 2
      ;;
  esac
done

log() {
  if [ "$JSON_MODE" -eq 1 ]; then
    echo "[install] $*" >&2
  else
    echo "[install] $*"
  fi
}

# In --json mode a bot must always get JSON on stdout, even when a step fails.
fail() {
  local msg="$1"
  if [ "$JSON_MODE" -eq 1 ]; then
    python3 -c 'import json,sys; print(json.dumps({"ok": False, "error": sys.argv[1]}))' "$msg"
  fi
  echo "ERROR: $msg" >&2
  exit 1
}

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="${REPO_DIR}/.venv"

if ! command -v python3 >/dev/null 2>&1; then
  echo "ERROR: python3 is required (>= 3.11)." >&2
  exit 1
fi
if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; then
  fail "python3 >= 3.11 is required (found $(python3 -V 2>&1))."
fi

# [render] adds cairosvg so quality scores compare pixels; it needs the system libcairo,
# and the server simply falls back to structural scoring when that is missing.
EXTRAS="dev,render"

log "Setting up Python virtual environment at ${VENV_DIR}..."
if command -v uv >/dev/null 2>&1; then
  if [ ! -d "${VENV_DIR}" ]; then
    uv venv "${VENV_DIR}" --python python3 >&2 || fail "uv venv failed"
  fi
  log "Installing vectorcraft-svg-mcp and dependencies via uv..."
  uv pip install --python "${VENV_DIR}/bin/python" -e "${REPO_DIR}[${EXTRAS}]" >&2 \
    || fail "uv pip install failed (see stderr)"
else
  if [ ! -d "${VENV_DIR}" ]; then
    python3 -m venv "${VENV_DIR}" >&2 || fail "python3 -m venv failed"
  fi
  log "Installing vectorcraft-svg-mcp and dependencies via pip..."
  "${VENV_DIR}/bin/pip" install --quiet --upgrade pip >&2 || fail "pip upgrade failed"
  "${VENV_DIR}/bin/pip" install --quiet -e "${REPO_DIR}[${EXTRAS}]" >&2 \
    || fail "pip install failed (see stderr)"
fi

VENV_PY="${VENV_DIR}/bin/python"
SERVER_BIN="${VENV_DIR}/bin/vectorcraft-svg-mcp"
MCP_JSON_PATH="${REPO_DIR}/.mcp.json"

log "Writing project-local MCP config to ${MCP_JSON_PATH}..."
"${VENV_PY}" - "${MCP_JSON_PATH}" "${SERVER_BIN}" "${REPO_DIR}" <<'PY'
import json, sys
from pathlib import Path

mcp_json_path = Path(sys.argv[1])
server_bin = sys.argv[2]
repo_dir = sys.argv[3]

config = {
    "mcpServers": {
        "vectorcraft-svg": {
            "command": server_bin,
            "args": [],
            "env": {
                "LOCAL_LLM_BASE_URL": "http://localhost:11434/v1",
                "LOCAL_LLM_MODEL": "qwen2.5-vl:7b",
                "HYBRID_QUALITY_THRESHOLD": "0.80",
            },
        }
    }
}
mcp_json_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
PY

SELFTEST_JSON="{}"
SELFTEST_PASSED="skipped"
if [ "$SKIP_TEST" -eq 0 ]; then
  log "Running end-to-end MCP stdio self-test..."
  if SELFTEST_JSON="$("${VENV_PY}" -m vectorcraft_svg_mcp.selftest)"; then
    SELFTEST_PASSED="true"
  else
    SELFTEST_PASSED="false"
    log "Self-test FAILED. Output: ${SELFTEST_JSON}"
  fi
fi

if [ "$JSON_MODE" -eq 1 ]; then
  "${VENV_PY}" - "${REPO_DIR}" "${VENV_PY}" "${SERVER_BIN}" "${MCP_JSON_PATH}" "${SELFTEST_PASSED}" "${SELFTEST_JSON}" <<'PY'
import json, sys
from pathlib import Path

repo_dir, venv_py, server_bin, mcp_json_path, selftest_passed, selftest_raw = sys.argv[1:7]
mcp_config = json.loads(Path(mcp_json_path).read_text(encoding="utf-8"))
try:
    selftest = json.loads(selftest_raw) if selftest_raw and selftest_raw != "{}" else None
except json.JSONDecodeError:
    selftest = {"raw_output": selftest_raw}

out = {
    "ok": selftest_passed != "false",
    "repo_dir": repo_dir,
    "venv_python": venv_py,
    "server_command": server_bin,
    "mcp_json_path": mcp_json_path,
    "mcp_config": mcp_config,
    "claude_code_add_cmd": f"claude mcp add vectorcraft-svg -- {server_bin}",
    "selftest_passed": {"true": True, "false": False}.get(selftest_passed),
    "selftest": selftest,
}
print(json.dumps(out, indent=2))
PY
else
  log "Installation complete!"
  echo ""
  echo "=== Ready-to-Use MCP Client Config (.mcp.json / Cursor / Claude Desktop) ==="
  cat "${MCP_JSON_PATH}"
  echo ""
  echo "=== Claude Code Registration ==="
  echo "claude mcp add vectorcraft-svg -- ${SERVER_BIN}"
  if [ "$SKIP_TEST" -eq 0 ]; then
    echo ""
    echo "=== Self-Test Summary ==="
    echo "${SELFTEST_JSON}"
  fi
fi

if [ "$SELFTEST_PASSED" = "false" ]; then
  exit 1
fi
