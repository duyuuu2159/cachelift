from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from .core import SafetyError, snapshot_tree

TIMEOUT_SECONDS = 5


def _run_path(label: str, command: list[str]) -> dict[str, Any]:
    record: dict[str, Any] = {"name": label, "command": command, "available": False}
    try:
        result = subprocess.run(command, capture_output=True, text=True,
                                encoding="utf-8", errors="replace",
                                timeout=TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        record["error"] = str(exc)
        return record
    record["exit_code"] = result.returncode
    record["stderr"] = result.stderr.strip()
    if result.returncode:
        record["error"] = f"command exited {result.returncode}"
        return record
    output = next((line.strip() for line in reversed(result.stdout.splitlines()) if line.strip()), "")
    candidate = Path(os.path.expandvars(os.path.expanduser(output)))
    if not output or not candidate.is_absolute():
        record["error"] = "manager returned an empty or non-absolute cache path"
        return record
    record["path"] = str(candidate)
    if not candidate.exists():
        record["error"] = "reported cache directory does not exist"
        return record
    try:
        snap = snapshot_tree(candidate, hash_files=False)
    except SafetyError as exc:
        record["error"] = str(exc)
        return record
    record.update({"available": True, "files": snap.file_count, "bytes": snap.total_bytes})
    return record


def scan_managers() -> list[dict[str, Any]]:
    """Ask installed tools for their cache path; never guess internal cache layout."""
    results: list[dict[str, Any]] = []
    npm = shutil.which("npm")
    if npm:
        results.append(_run_path("npm", [npm, "config", "get", "cache"]))
    else:
        results.append({"name": "npm", "available": False, "error": "npm not found on PATH"})

    results.append(_run_path("pip", [sys.executable, "-m", "pip", "cache", "dir"]))

    uv = shutil.which("uv")
    if uv:
        results.append(_run_path("uv", [uv, "cache", "dir"]))
    else:
        results.append({"name": "uv", "available": False, "error": "uv not found on PATH"})
    return results
