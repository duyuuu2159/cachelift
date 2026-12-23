from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from . import zh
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
    parser.add_argument("--json", action="store_true", help=(
        "输出原始 JSON，供脚本使用" if isinstance(parser, zh.ChineseParser) else "emit machine-readable JSON"
    ))


def _emit(value: Any, as_json: bool, *, summary: str | None = None) -> None:
    if summary and not as_json:
        print(zh.summary(summary, value))
    elif as_json:
        print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))
    elif isinstance(value, list):
        for item in value:
            print(json.dumps(item, ensure_ascii=False, sort_keys=True))
    else:
        print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def build_parser(lang: str = "en") -> argparse.ArgumentParser:
    chinese = lang == "zh-CN"
    parser_type = zh.ChineseParser if chinese else argparse.ArgumentParser
    parser = parser_type(
        prog="cachelift",
        allow_abbrev=False,
        description=("安全迁移开发缓存，校验副本并保留回滚备份。" if chinese else
                     "Safely relocate developer caches with verification and rollback."),
    )
    parser.add_argument("--lang", choices=("en", "zh-CN"), default=lang,
                        help="界面语言（默认 en）" if chinese else "display language (default: en)")
    parser.add_argument("--version", action="version", version="CacheLift 0.1.0",
                        help="显示版本号并退出" if chinese else "show program's version number and exit")
    sub = parser.add_subparsers(dest="command", required=True,
                                title="命令" if chinese else "positional arguments")

    def command(name: str, en: str, cn: str) -> argparse.ArgumentParser:
        return sub.add_parser(name, help=cn if chinese else en, description=cn if chinese else None)

    scan = command("scan", "discover npm, pip and uv cache roots (read-only)",
                   "查询 npm、pip 和 uv 的缓存目录与大小（只读）")
    plan = command("plan", "preview an explicit source-to-drive relocation (read-only)",
                   "预览迁移所需空间，不改动文件（只读）")
    move = command("move", "copy, verify, retain backup, then install a junction",
                   "复制并校验缓存，保留原备份，再建立目录联接")
    verify = command("verify", "verify a recorded junction and destination",
                     "核对原路径的目录联接和目标目录")
    undo = command("rollback", "restore the original cache path; keep the D: copy",
                   "恢复原路径，保留目标盘上的副本")
    finish = command("finalize", "delete the retained original backup to reclaim its drive space",
                     "永久删除原备份，释放源盘空间")
    recover_parser = command("recover", "reconcile an interrupted transaction when state is unambiguous",
                             "仅在状态明确时恢复中断的事务")
    status = command("status", "list local transaction records", "列出本地迁移记录（只读）")

    for child in (plan, move):
        child.add_argument("source", type=Path, help="要迁移的缓存目录" if chinese else None)
        child.add_argument("--to", required=True, type=Path, dest="destination_root",
                           help="另一块固定本地磁盘上已存在的目标根目录" if chinese else None)
    for child in (verify, undo, finish, recover_parser):
        child.add_argument("transaction_id", help="用 status 查看事务 ID" if chinese else None)
    for child in (move, verify, undo, finish, recover_parser, status):
        child.add_argument("--state-dir", type=Path, default=default_state_dir(),
                           help="事务日志目录" if chinese else None)
    for child in (scan, plan, status):
        _add_json(child)

    move.add_argument("--yes", action="store_true",
                      help="确认修改文件系统，请先用 plan 预览" if chinese else "confirm the filesystem change")
    undo.add_argument("--yes", action="store_true",
                      help="确认恢复原路径" if chinese else "confirm restoring the original path")
    finish.add_argument("--yes", action="store_true",
                        help="确认永久删除原备份，此操作不可逆" if chinese else "confirm irreversible backup deletion")
    return parser


def _language(argv: list[str]) -> str:
    # Only inspect leading global options, not paths or subcommand arguments.
    language = "en"
    tokens = iter(argv)
    for option in tokens:
        if option == "--lang":
            language = next(tokens, "en")
        elif option.startswith("--lang="):
            language = option.partition("=")[2]
        else:
            break
    return language


def run(argv: list[str] | None = None) -> int:
    # Select the help language before argparse handles an early --help exit.
    argv = sys.argv[1:] if argv is None else argv
    parser = build_parser(_language(argv))
    args = parser.parse_args(argv)
    chinese = args.lang == "zh-CN"
    summary = args.command if chinese else None
    try:
        if args.command == "scan":
            _emit(scan_managers(), args.json, summary=summary)
            return 0
        if args.command == "plan":
            result = make_plan(args.source, args.destination_root)
            _emit(result, args.json, summary=summary)
            return 0 if result["enough_space"] else 1
        if args.command == "move":
            if not args.yes:
                raise SafetyError("move 会修改目录，请先用 cachelift plan 预览，再用 --yes 确认。" if chinese else
                                  "move changes directories; review `cachelift plan` then pass --yes")
            journal = apply_move(args.source, args.destination_root, args.state_dir)
            _emit(journal, True)
            return 0
        if args.command == "verify":
            result = verify_transaction(args.transaction_id, args.state_dir)
            _emit(result, True)
            return 0 if result["verified"] else 1
        if args.command == "rollback":
            if not args.yes:
                raise SafetyError("rollback 会恢复原路径，请用 --yes 确认。" if chinese else
                                  "rollback changes the source path; pass --yes to confirm")
            _emit(rollback(args.transaction_id, args.state_dir), True)
            return 0
        if args.command == "finalize":
            if not args.yes:
                raise SafetyError("finalize 将永久删除原备份，此操作不可逆。请用 --yes 确认。" if chinese else
                                  "finalize permanently deletes the original backup; pass --yes to confirm")
            _emit(finalize(args.transaction_id, args.state_dir), True)
            return 0
        if args.command == "recover":
            _emit(recover(args.transaction_id, args.state_dir), True)
            return 0
        if args.command == "status":
            _emit(list_transactions(args.state_dir), args.json, summary=summary)
            return 0
    except SafetyError as exc:
        message = f"错误：{zh.diagnostic(str(exc))}" if chinese else f"error: {exc}"
        print(f"cachelift: {message}", file=sys.stderr)
        return 2
    return 2


def main() -> None:
    # A redirected Windows console may default to a Western code page.
    if _language(sys.argv[1:]) == "zh-CN":
        for stream in (sys.stdout, sys.stderr):
            if getattr(stream, "encoding", None) and hasattr(stream, "reconfigure"):
                try:
                    "中文".encode(stream.encoding)
                except UnicodeEncodeError:
                    stream.reconfigure(encoding="utf-8")
    raise SystemExit(run())
