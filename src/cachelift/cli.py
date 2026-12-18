from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from .core import (
    SafetyError,
    apply_move,
    finalize,
    list_transactions,
    make_plan,
    recover,
    rollback,
    verify_transaction,
)
from .discovery import scan_managers


def default_state_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA")
        if base:
            return Path(base) / "CacheLift" / "transactions"
    return Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")) / "cachelift"


def _add_json(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")


def _emit(value: Any, as_json: bool) -> None:
    if as_json:
        print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))
    elif isinstance(value, list):
        for item in value:
            print(json.dumps(item, ensure_ascii=False, sort_keys=True))
    else:
        print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="cachelift", description="Safely relocate developer caches with verification and rollback.")
    parser.add_argument("--version", action="version", version="CacheLift 0.1.0")
    sub = parser.add_subparsers(dest="command", required=True)

    scan = sub.add_parser("scan", help="discover npm, pip and uv cache roots (read-only)")
    _add_json(scan)

    plan = sub.add_parser("plan", help="preview an explicit source-to-drive relocation (read-only)")
    plan.add_argument("source", type=Path)
    plan.add_argument("--to", required=True, type=Path, dest="destination_root")
    _add_json(plan)

    move = sub.add_parser("move", help="copy, verify, retain backup, then install a junction")
    move.add_argument("source", type=Path)
    move.add_argument("--to", required=True, type=Path, dest="destination_root")
    move.add_argument("--state-dir", type=Path, default=default_state_dir())
    move.add_argument("--yes", action="store_true", help="confirm the filesystem change")

    verify = sub.add_parser("verify", help="verify a recorded junction and destination")
    verify.add_argument("transaction_id")
    verify.add_argument("--state-dir", type=Path, default=default_state_dir())

    undo = sub.add_parser("rollback", help="restore the original cache path; keep the D: copy")
    undo.add_argument("transaction_id")
    undo.add_argument("--state-dir", type=Path, default=default_state_dir())
    undo.add_argument("--yes", action="store_true", help="confirm restoring the original path")

    finish = sub.add_parser("finalize", help="delete the retained original backup to reclaim its drive space")
    finish.add_argument("transaction_id")
    finish.add_argument("--state-dir", type=Path, default=default_state_dir())
    finish.add_argument("--yes", action="store_true", help="confirm irreversible backup deletion")

    recover_parser = sub.add_parser("recover", help="reconcile an interrupted transaction when state is unambiguous")
    recover_parser.add_argument("transaction_id")
    recover_parser.add_argument("--state-dir", type=Path, default=default_state_dir())

    status = sub.add_parser("status", help="list local transaction records")
    status.add_argument("--state-dir", type=Path, default=default_state_dir())
    _add_json(status)
    return parser


def run(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "scan":
            _emit(scan_managers(), args.json)
            return 0
        if args.command == "plan":
            result = make_plan(args.source, args.destination_root)
            _emit(result, args.json)
            return 0 if result["enough_space"] else 1
        if args.command == "move":
            if not args.yes:
                raise SafetyError("move changes directories; review `cachelift plan` then pass --yes")
            journal = apply_move(args.source, args.destination_root, args.state_dir)
            _emit(journal, True)
            return 0
        if args.command == "verify":
            result = verify_transaction(args.transaction_id, args.state_dir)
            _emit(result, True)
            return 0 if result["verified"] else 1
        if args.command == "rollback":
            if not args.yes:
                raise SafetyError("rollback changes the source path; pass --yes to confirm")
            _emit(rollback(args.transaction_id, args.state_dir), True)
            return 0
        if args.command == "finalize":
            if not args.yes:
                raise SafetyError("finalize permanently deletes the original backup; pass --yes to confirm")
            _emit(finalize(args.transaction_id, args.state_dir), True)
            return 0
        if args.command == "recover":
            _emit(recover(args.transaction_id, args.state_dir), True)
            return 0
        if args.command == "status":
            _emit(list_transactions(args.state_dir), args.json)
            return 0
    except SafetyError as exc:
        print(f"cachelift: error: {exc}", file=sys.stderr)
        return 2
    return 2


def main() -> None:
    raise SystemExit(run())
