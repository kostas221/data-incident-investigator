"""CLI entry points for `dii inspect`, `dii register`, and `dii registry` (C1)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from bundle_registry import inspect_bundle, list_registry_entries, register_bundle
from contracts import ContractError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Inspect and register local DII incident bundles.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_inspect = sub.add_parser("inspect", help="Validate bundle compatibility without modifying the registry.")
    p_inspect.add_argument("bundle", type=Path)

    p_reg = sub.add_parser("register", help="Validate and register an immutable local bundle.")
    p_reg.add_argument("bundle", type=Path)
    p_reg.add_argument("--confirm", action="store_true", help="Confirm declared grain, period, amount, and control.")
    p_reg.add_argument("--replace", action="store_true", help="Allow replacing an existing project_id digest.")
    p_reg.add_argument("--registry", type=Path, default=None)

    p_list = sub.add_parser("registry", help="List built-in and registered projects.")
    p_list.add_argument("--registry", type=Path, default=None)

    args = parser.parse_args(argv)
    if args.cmd == "inspect":
        report = inspect_bundle(args.bundle)
        print(json.dumps(report, indent=2))
        return 0 if report["compatible"] else 2
    if args.cmd == "register":
        try:
            entry = register_bundle(
                args.bundle,
                registry_path=args.registry,
                confirm=args.confirm,
                replace=args.replace,
            )
        except ContractError as exc:
            print(json.dumps({"registered": False, "error": str(exc)}, indent=2))
            return 2
        print(json.dumps({"registered": True, "entry": entry}, indent=2))
        return 0
    if args.cmd == "registry":
        print(json.dumps(list_registry_entries(registry_path=args.registry), indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
