"""Simplified Chinese presentation for interactive, read-only CLI commands."""
from __future__ import annotations

import argparse
import sys
from typing import Any, NoReturn


class ChineseParser(argparse.ArgumentParser):
    """Keep option names, IDs, paths and third-party diagnostics intact."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs, add_help=False)
        self.add_argument("-h", "--help", action="help", help="显示帮助并退出")

    def format_usage(self) -> str:
        return super().format_usage().replace("usage: ", "用法：", 1)

    def format_help(self) -> str:
        return (super().format_help()
                .replace("usage: ", "用法：", 1)
                .replace("positional arguments:", "位置参数：")
                .replace("options:", "选项：")
                .replace("命令:", "命令："))

    def error(self, message: str) -> NoReturn:
        for prefix, translated in (
            ("the following arguments are required: ", "缺少必需参数："),
            ("unrecognized arguments: ", "无法识别的参数："),
            ("argument command: invalid choice: ", "未知命令："),
        ):
            if message.startswith(prefix):
                message = translated + message.removeprefix(prefix)
                break
        message = message.replace(" (choose from ", " (可选值：").replace(
            ": expected one argument", " 需要一个值"
        )
        self.print_usage(sys.stderr)
        self.exit(2, f"{self.prog}: 错误：{message}\n")


def diagnostic(message: str) -> str:
    translations = {
        "invalid transaction ID": "事务 ID 无效，请用 status 查看完整 ID。",
        "destination must be on a different drive from the source": "目标根目录必须位于另一块磁盘。",
        "source and destination root overlap; choose a separate destination directory":
            "源目录与目标根目录重叠，请选择独立的目标目录。",
        "manager returned an empty or non-absolute cache path": "工具返回的缓存路径为空或不是绝对路径。",
        "reported cache directory does not exist": "工具报告的缓存目录不存在。",
        "npm not found on PATH": "PATH 中未找到 npm。",
        "uv not found on PATH": "PATH 中未找到 uv。",
        "apply/rollback/finalize are Windows-only; scan and plan remain portable":
            "此操作需要 Windows 上的固定本地磁盘。",
    }
    for prefix, label in (
        ("source is unavailable: ", "无法访问源目录："),
        ("destination root is unavailable: ", "无法访问目标根目录："),
        ("destination already exists: ", "目标目录已存在："),
        ("cannot read transaction journal ", "无法读取事务日志："),
        ("command exited ", "查询命令退出码："),
    ):
        if message.startswith(prefix):
            return label + message.removeprefix(prefix)
    return translations.get(message, message)


def _size(count: int) -> str:
    for unit, divisor in (("TiB", 2**40), ("GiB", 2**30), ("MiB", 2**20), ("KiB", 1024)):
        if count >= divisor:
            return f"{count / divisor:.2f} {unit}（{count:,} 字节）"
    return f"{count:,} 字节"


def summary(command: str, data: Any) -> str:
    if command == "plan":
        required = data["required_bytes_with_margin"]
        free = data["free_bytes"]
        verdict = "空间充足" if data["enough_space"] else f"空间不足，还差 {_size(required - free)}"
        return "\n".join((
            "迁移预览（只读，未修改文件或包管理器配置）",
            f"源目录：{data['source']}",
            f"目标路径示例：{data['destination_example']}",
            f"缓存：{data['files']:,} 个文件，共 {_size(data['bytes'])}",
            f"所需空间（含预留）：{_size(required)}",
            f"目标盘可用空间：{_size(free)}",
            f"结论：{verdict}",
        ))
    if command == "scan":
        lines = []
        for record in data:
            if record["available"]:
                info = f"{record['path']} | {record['files']:,} 个文件 | {_size(record['bytes'])}"
            else:
                info = "不可用：" + diagnostic(record.get("error", "无详细信息"))
            lines.append(f"{record['name']}：{info}")
        return "\n".join(lines) or "未发现可查询的包管理器。"
    phases = {
        "prepared": "已准备", "copying": "复制中", "staged_verified": "暂存副本已校验",
        "target_ready": "目标就绪", "source_backed_up": "源目录已备份",
        "committed": "迁移完成，已保留原备份", "finalizing": "正在清理备份",
        "finalize_incomplete": "备份清理未完成", "finalized": "原备份已清理",
        "rolled_back": "已回滚", "rolled_back_after_finalize": "已从目标副本恢复",
        "recovered_original": "原目录已恢复", "recovered_source_intact": "源目录完好",
        "unreadable": "无法读取日志",
    }
    lines = []
    for record in data:
        phase = str(record.get("phase", "未知"))
        lines.append(f"事务 {record['id']} | {phases.get(phase, phase)} | "
                     f"{record.get('source') or record.get('journal', '')}")
    return "\n".join(lines) or "尚无本地迁移记录。"
