"""CLI tests use fixtures only; no package managers or real caches are touched."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from cachelift import cli

ZH = ("--lang", "zh-CN")
PLAN = {
    "source": "C:/开发 cache",
    "destination_example": "D:/目标/开发 cache-cachelift",
    "files": 2,
    "bytes": 1024,
    "required_bytes_with_margin": 4096,
    "free_bytes": 2048,
    "enough_space": False,
    "dry_run": True,
}


def invoke(*argv: str) -> tuple[int, str, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        try:
            code = cli.run(list(argv))
        except SystemExit as exc:
            code = exc.code
    return code, stdout.getvalue(), stderr.getvalue()


class LanguageTests(unittest.TestCase):
    def test_all_commands_have_chinese_help(self):
        for command in ("scan", "plan", "move", "verify", "rollback", "finalize", "recover", "status"):
            with self.subTest(command=command):
                code, out, err = invoke(*ZH, command, "--help")
                self.assertEqual((code, err), (0, ""))
                self.assertIn("显示帮助并退出", out)
                self.assertIn("用法：", out)
                if command == "finalize":
                    self.assertIn("不可逆", out)

    def test_english_remains_default_after_chinese(self):
        self.assertIn("安全迁移", invoke("--lang=zh-CN", "--help")[1])
        self.assertIn("Safely relocate", invoke("--help")[1])
        self.assertEqual(invoke("--help"), invoke("--lang", "en", "--help"))
        self.assertEqual(invoke(*ZH, "--version"), invoke("--version"))

    def test_unsupported_language_and_missing_arguments(self):
        self.assertEqual(invoke("--lang", "unknown", "scan")[0], 2)
        code, out, err = invoke(*ZH, "plan", "来源")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("缺少必需参数：--to", err)

    def test_plan_insufficient_space_shows_exact_shortfall(self):
        with patch.object(cli, "make_plan", return_value=PLAN) as plan:
            code, out, err = invoke(*ZH, "plan", "来源", "--to", "目的")
        plan.assert_called_once_with(Path("来源"), Path("目的"))
        self.assertEqual((code, err), (1, ""))
        self.assertIn("空间不足，还差 2.00 KiB", out)
        self.assertIn("目标路径示例", out)
        self.assertIn("未修改文件", out)

    def test_plan_exact_fit(self):
        with patch.object(cli, "make_plan", return_value={**PLAN, "free_bytes": 4096, "enough_space": True}):
            code, out, err = invoke(*ZH, "plan", "来源", "--to", "目的")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("空间充足", out)

    def test_json_is_language_independent(self):
        for argv, fn, value in (
            (("plan", "a", "--to", "b"), "make_plan", PLAN),
            (("scan",), "scan_managers", [{"name": "npm", "available": False}]),
            (("status",), "list_transactions", [{"id": "test", "phase": "committed"}]),
        ):
            with self.subTest(command=argv[0]), patch.object(cli, fn, return_value=value):
                original = invoke(*argv, "--json")
                self.assertEqual(invoke(*ZH, *argv, "--json"), original)
                self.assertEqual(json.loads(original[1]), value)

    def test_scan_shows_paths_and_missing_managers(self):
        rows = [
            {"name": "pip", "available": True, "path": "C:/开发 cache", "files": 2, "bytes": 5},
            {"name": "uv", "available": False, "error": "uv not found on PATH"},
        ]
        with patch.object(cli, "scan_managers", return_value=rows):
            code, out, err = invoke(*ZH, "scan")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("C:/开发 cache", out)
        self.assertIn("未找到 uv", out)

    def test_empty_status_read_only(self):
        with TemporaryDirectory() as tmp:
            state = Path(tmp) / "空白事务"
            self.assertEqual(invoke(*ZH, "status", "--state-dir", str(state)), (0, "尚无本地迁移记录。\n", ""))
            self.assertFalse(state.exists())

    def test_status_preserves_unrecognized_phases(self):
        rows = [{"id": "a", "phase": "future_phase"}, {"id": "b", "phase": "finalized"}]
        with patch.object(cli, "list_transactions", return_value=rows):
            out = invoke(*ZH, "status")[1]
        self.assertIn("future_phase", out)
        self.assertIn("原备份已清理", out)

    def test_no_confirm_no_mutation(self):
        for args, fn in (
            (("move", "a", "--to", "b"), "apply_move"),
            (("rollback", "id"), "rollback"),
            (("finalize", "id"), "finalize"),
        ):
            with self.subTest(command=args[0]), patch.object(cli, fn) as action:
                code, out, err = invoke(*ZH, *args)
                self.assertEqual((code, out), (2, ""))
                self.assertIn("--yes", err)
                self.assertIn("确认", err)
                action.assert_not_called()

    def test_redirected_chinese_help_handles_legacy_codepages(self):
        for encoding, expected in (("cp1252", "utf-8"), ("gbk", "gbk")):
            with self.subTest(encoding=encoding):
                result = subprocess.run(
                    [sys.executable, "-m", "cachelift", *ZH, "plan", "--help"],
                    env={**os.environ, "PYTHONIOENCODING": encoding},
                    capture_output=True, check=True,
                )
                self.assertIn("预览迁移", result.stdout.decode(expected))
                self.assertEqual(result.stderr, b"")

    def test_invalid_transaction_id(self):
        code, out, err = invoke(*ZH, "verify", "not-an-id")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("事务 ID 无效", err)
