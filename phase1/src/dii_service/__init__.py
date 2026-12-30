"""Source checkout launcher for the v1.1 service and read-only MCP server."""
import subprocess
import sys
from pathlib import Path

_COMMANDS = {
    "serve": "serve.py",
    "mcp": "mcp_server.py",
}


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else None
    if cmd not in _COMMANDS:
        raise SystemExit("Usage: dii serve --local | --postgres  OR  dii mcp")
    script = Path(__file__).resolve().parents[2] / _COMMANDS[cmd]
    if not script.is_file():
        raise SystemExit(f"Run from the DII source checkout with uv run dii {cmd}")
    raise SystemExit(subprocess.call([sys.executable, str(script), *sys.argv[2:]]))
