"""Source checkout launcher for the v1.1 service, read-only MCP server, and doctor check."""
import subprocess
import sys
from pathlib import Path

_COMMANDS = {
    "serve": ("serve.py", []),
    "mcp": ("mcp_server.py", []),
    "doctor": ("doctor.py", []),
    "inspect": ("bundle_cli.py", ["inspect"]),
    "register": ("bundle_cli.py", ["register"]),
    "registry": ("bundle_cli.py", ["registry"]),
}


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else None
    if cmd not in _COMMANDS:
        raise SystemExit(
            "Usage: dii serve --local | --postgres  |  dii mcp  |  dii doctor  |  "
            "dii inspect <bundle>  |  dii register <bundle> --confirm  |  dii registry"
        )
    filename, prefix = _COMMANDS[cmd]
    script = Path(__file__).resolve().parents[2] / filename
    if not script.is_file():
        raise SystemExit(f"Run from the DII source checkout with uv run dii {cmd}")
    raise SystemExit(subprocess.call([sys.executable, str(script), *prefix, *sys.argv[2:]]))
