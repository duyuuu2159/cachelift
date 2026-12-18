from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import sys
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterable

from .junctions import create_junction, is_junction, junction_target, remove_junction

SCHEMA = 1
REPARSE_POINT = 0x400
CHUNK_SIZE = 1024 * 1024
MIN_FREE_MARGIN = 64 * 1024 * 1024


class SafetyError(RuntimeError):
    """Raised when a requested operation does not satisfy a safety invariant."""


@dataclass(frozen=True)
class Entry:
    relative_path: str
    kind: str
    size: int
    mtime_ns: int
    sha256: str | None = None


@dataclass(frozen=True)
class Snapshot:
    entries: tuple[Entry, ...]
    total_bytes: int
    file_count: int
    tree_sha256: str


def _has_reparse(st: os.stat_result) -> bool:
    return bool(getattr(st, "st_file_attributes", 0) & REPARSE_POINT)


def _real_directory(path: Path, *, label: str) -> Path:
    try:
        st = path.lstat()
    except OSError as exc:
        raise SafetyError(f"{label} is unavailable: {path}: {exc}") from exc
    if _has_reparse(st) or stat.S_ISLNK(st.st_mode):
        raise SafetyError(f"{label} must not be a symlink/junction/reparse point: {path}")
    if not stat.S_ISDIR(st.st_mode):
        raise SafetyError(f"{label} must be a directory: {path}")
    return path.resolve(strict=True)


def _check_ancestors(path: Path, *, label: str) -> None:
    # Refuse reparse-point parents too: resolving them silently changes scope.
    current = path
    while True:
        try:
            st = current.lstat()
        except OSError as exc:
            raise SafetyError(f"cannot inspect {label} path component {current}: {exc}") from exc
        if _has_reparse(st) or stat.S_ISLNK(st.st_mode):
            raise SafetyError(f"{label} traverses a symlink/junction/reparse point: {current}")
        if current.parent == current:
            break
        current = current.parent


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _local_drive(path: Path, *, label: str) -> str:
    if os.name != "nt":
        raise SafetyError("apply/rollback/finalize are Windows-only; scan and plan remain portable")
    raw = str(path)
    if raw.startswith("\\\\") or not path.drive:
        raise SafetyError(f"{label} must be on a local fixed drive, not UNC/network: {path}")
    import ctypes
    root = path.anchor
    get_drive_type = ctypes.WinDLL("kernel32", use_last_error=True).GetDriveTypeW
    get_drive_type.argtypes = [ctypes.c_wchar_p]
    get_drive_type.restype = ctypes.c_uint
    # DRIVE_FIXED == 3. Floppies, removable, remote and RAM drives are rejected.
    if get_drive_type(root) != 3:
        raise SafetyError(f"{label} must be on a fixed local drive: {path}")
    return path.drive.casefold()


def _digest_file(path: Path) -> tuple[int, int, str]:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        before = os.fstat(stream.fileno())
        while True:
            chunk = stream.read(CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
        after = os.fstat(stream.fileno())
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise SafetyError(f"file changed while being read: {path}")
    return after.st_size, after.st_mtime_ns, digest.hexdigest()


def snapshot_tree(root: Path, *, hash_files: bool = True) -> Snapshot:
    root = _real_directory(root, label="source")
    _check_ancestors(root, label="source")
    entries: list[Entry] = []
    stack: list[tuple[Path, str]] = [(root, "")]
    total = 0
    count = 0
    while stack:
        directory, relative_parent = stack.pop()
        try:
            children = list(os.scandir(directory))
        except OSError as exc:
            raise SafetyError(f"cannot read directory {directory}: {exc}") from exc
        children.sort(key=lambda e: e.name.casefold(), reverse=True)
        for child in children:
            path = Path(child.path)
            relative = f"{relative_parent}/{child.name}" if relative_parent else child.name
            try:
                st = child.stat(follow_symlinks=False)
            except OSError as exc:
                raise SafetyError(f"cannot inspect {path}: {exc}") from exc
            if _has_reparse(st) or stat.S_ISLNK(st.st_mode):
                raise SafetyError(f"cache contains a reparse point; refusing to follow it: {path}")
            if stat.S_ISDIR(st.st_mode):
                entries.append(Entry(relative, "dir", 0, st.st_mtime_ns))
                stack.append((path, relative))
            elif stat.S_ISREG(st.st_mode):
                digest = None
                size, mtime_ns = st.st_size, st.st_mtime_ns
                if hash_files:
                    size, mtime_ns, digest = _digest_file(path)
                entries.append(Entry(relative, "file", size, mtime_ns, digest))
                total += size
                count += 1
            else:
                raise SafetyError(f"cache contains a non-regular filesystem object: {path}")
    entries.sort(key=lambda e: e.relative_path.casefold())
    canonical = "\n".join(
        f"{e.kind}\0{e.relative_path}\0{e.size if e.kind == 'file' else 0}\0{e.sha256 or ''}"
        for e in entries
    ).encode("utf-8", "surrogatepass")
    return Snapshot(tuple(entries), total, count, hashlib.sha256(canonical).hexdigest())


def _check_snapshot_metadata(root: Path, expected: Snapshot) -> None:
    actual = snapshot_tree(root, hash_files=False)
    # Directory mtimes can change as Windows enumerates or scans a tree. File
    # bytes and file mtimes still detect writes; directory names detect adds/removes.
    expected_shape = [(e.relative_path, e.kind, e.size if e.kind == "file" else 0,
                       e.mtime_ns if e.kind == "file" else 0) for e in expected.entries]
    actual_shape = [(e.relative_path, e.kind, e.size if e.kind == "file" else 0,
                     e.mtime_ns if e.kind == "file" else 0) for e in actual.entries]
    if expected_shape != actual_shape:
        raise SafetyError("source tree changed during copy; original was not replaced")


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    data = json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    with temporary.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _journal_path(state_dir: Path, txid: str) -> Path:
    try:
        parsed = uuid.UUID(txid)
    except ValueError as exc:
        raise SafetyError("invalid transaction ID") from exc
    return state_dir / f"{parsed}.json"


def _write_journal(state_dir: Path, journal: dict[str, Any]) -> None:
    _atomic_json(_journal_path(state_dir, journal["id"]), journal)


def load_journal(state_dir: Path, txid: str) -> dict[str, Any]:
    path = _journal_path(state_dir, txid)
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SafetyError(f"cannot read transaction journal {path}: {exc}") from exc
    if value.get("schema") != SCHEMA or value.get("id") != str(uuid.UUID(txid)):
        raise SafetyError("journal schema or identity mismatch")
    required = {"source", "target", "stage", "backup", "phase", "id"}
    if not required.issubset(value):
        raise SafetyError("journal is incomplete; refusing to guess")
    _validate_journal_paths(value)
    return value


def _validate_journal_paths(journal: dict[str, Any]) -> None:
    """Reject edited, relative, overlapping, or reparse-traversing journal paths."""
    txid = str(uuid.UUID(journal["id"]))
    paths: dict[str, Path] = {}
    for key in ("source", "destination_root", "target", "stage", "backup"):
        raw = journal.get(key)
        if not isinstance(raw, str) or not raw:
            raise SafetyError(f"journal has invalid {key} path")
        candidate = Path(raw)
        if not candidate.is_absolute() or os.path.normcase(os.path.normpath(raw)) != os.path.normcase(raw):
            raise SafetyError(f"journal {key} path must be absolute and normalized")
        paths[key] = candidate
    source = paths["source"]
    destination_root = paths["destination_root"]
    if source.name in {"", ".", ".."} or source.parent == source:
        raise SafetyError("journal source path is invalid")
    expected_target = destination_root / f"{source.name}-cachelift-{txid[:8]}"
    expected_stage = destination_root / f".cachelift-stage-{txid}"
    expected_backup = source.parent / f"{source.name}.cachelift-backup-{txid[:8]}"
    for key, expected in (("target", expected_target), ("stage", expected_stage), ("backup", expected_backup)):
        if os.path.normcase(str(paths[key])) != os.path.normcase(str(expected)):
            raise SafetyError(f"journal {key} path does not match the transaction identity")
    _check_ancestors(source.parent, label="journal source parent")
    _check_ancestors(destination_root, label="journal destination root")
    # The source itself may be a recorded junction after commit; its parent may not.
    if _is_within(paths["target"], source) or _is_within(source, paths["target"]):
        raise SafetyError("journal source and target overlap")


def _acquire_lock(state_dir: Path, source: Path) -> Path:
    lock_dir = state_dir / "locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(os.path.normcase(str(source)).encode("utf-8")).hexdigest()
    lock = lock_dir / f"{key}.lock"
    try:
        with lock.open("x", encoding="ascii") as stream:
            stream.write(f"pid={os.getpid()}\ncreated={time.time_ns()}\n")
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError as exc:
        raise SafetyError(f"another CacheLift operation may be active for {source}; inspect {lock}") from exc
    return lock


def _release_lock(lock: Path) -> None:
    try:
        lock.unlink()
    except FileNotFoundError:
        pass


def _validate_paths(source: Path, destination_root: Path) -> tuple[Path, Path]:
    source = _real_directory(source, label="source")
    destination_root = _real_directory(destination_root, label="destination root")
    _check_ancestors(source, label="source")
    _check_ancestors(destination_root, label="destination")
    _local_drive(source, label="source")
    _local_drive(destination_root, label="destination")
    if _is_within(destination_root, source) or _is_within(source, destination_root):
        raise SafetyError("source and destination root overlap; choose a separate destination directory")
    if _local_drive(source, label="source") == _local_drive(destination_root, label="destination"):
        # A same-volume move is not a meaningful space relocation and can mask mistakes.
        raise SafetyError("destination must be on a different drive from the source")
    return source, destination_root


def make_plan(source: Path, destination_root: Path) -> dict[str, Any]:
    source, destination_root = _validate_paths(source, destination_root)
    snap = snapshot_tree(source, hash_files=False)
    destination = destination_root / f"{source.name}-cachelift"
    if destination.exists() or destination.is_symlink():
        raise SafetyError(f"destination already exists: {destination}")
    disk = shutil.disk_usage(destination_root)
    required = snap.total_bytes + max(MIN_FREE_MARGIN, snap.total_bytes // 20)
    return {
        "source": str(source),
        "destination_root": str(destination_root),
        "destination_example": str(destination),
        "files": snap.file_count,
        "bytes": snap.total_bytes,
        "free_bytes": disk.free,
        "required_bytes_with_margin": required,
        "enough_space": disk.free >= required,
        "dry_run": True,
        "notice": "Plan only: no files or package-manager settings were changed.",
    }


def _copy_tree_verified(source: Path, stage: Path, expected: Snapshot) -> None:
    stage.mkdir()
    dirs = [e for e in expected.entries if e.kind == "dir"]
    for entry in dirs:
        (stage / Path(*entry.relative_path.split("/"))).mkdir(parents=True, exist_ok=True)
    files = [e for e in expected.entries if e.kind == "file"]
    for entry in files:
        src = source / Path(*entry.relative_path.split("/"))
        dst = stage / Path(*entry.relative_path.split("/"))
        dst.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        try:
            with src.open("rb") as inp, dst.open("xb") as out:
                before = os.fstat(inp.fileno())
                if (before.st_size, before.st_mtime_ns) != (entry.size, entry.mtime_ns):
                    raise SafetyError(f"source changed before copy: {src}")
                while True:
                    chunk = inp.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    digest.update(chunk)
                    out.write(chunk)
                out.flush()
                os.fsync(out.fileno())
                after = os.fstat(inp.fileno())
            if (after.st_size, after.st_mtime_ns) != (entry.size, entry.mtime_ns):
                raise SafetyError(f"source changed during copy: {src}")
            if digest.hexdigest() != entry.sha256:
                raise SafetyError(f"source content changed since plan: {src}")
            shutil.copystat(src, dst, follow_symlinks=False)
            # Verify bytes on the destination volume, not just the source stream.
            _, _, copied_hash = _digest_file(dst)
            if copied_hash != entry.sha256:
                raise SafetyError(f"destination verification failed: {dst}")
        except OSError as exc:
            raise SafetyError(f"copy failed for {src}: {exc}") from exc
    source_after = snapshot_tree(source, hash_files=True)
    if source_after.tree_sha256 != expected.tree_sha256:
        raise SafetyError("source content changed during copy; original was not replaced")
    copied = snapshot_tree(stage, hash_files=True)
    if copied.tree_sha256 != expected.tree_sha256:
        raise SafetyError("staged tree manifest does not match source")


def apply_move(source: Path, destination_root: Path, state_dir: Path) -> dict[str, Any]:
    source, destination_root = _validate_paths(source, destination_root)
    state_dir = state_dir.resolve()
    state_dir.mkdir(parents=True, exist_ok=True)
    lock = _acquire_lock(state_dir, source)
    try:
        # Hash before any source mutation; copy compares every byte to this manifest.
        expected = snapshot_tree(source, hash_files=True)
        disk = shutil.disk_usage(destination_root)
        required = expected.total_bytes + max(MIN_FREE_MARGIN, expected.total_bytes // 20)
        if disk.free < required:
            raise SafetyError(f"insufficient free space: need at least {required} bytes, have {disk.free}")
        txid = str(uuid.uuid4())
        safe_name = f"{source.name}-cachelift-{txid[:8]}"
        target = destination_root / safe_name
        stage = destination_root / f".cachelift-stage-{txid}"
        backup = source.parent / f"{source.name}.cachelift-backup-{txid[:8]}"
        if target.exists() or stage.exists() or backup.exists():
            raise SafetyError("generated transaction path already exists; refusing to overwrite")
        journal: dict[str, Any] = {
            "schema": SCHEMA,
            "id": txid,
            "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "phase": "prepared",
            "source": str(source),
            "destination_root": str(destination_root),
            "target": str(target),
            "stage": str(stage),
            "backup": str(backup),
            "manifest_sha256": expected.tree_sha256,
            "file_count": expected.file_count,
            "total_bytes": expected.total_bytes,
            "rollback_semantics": "restore original backup; keep relocated target untouched",
        }
        _write_journal(state_dir, journal)
        try:
            journal["phase"] = "copying"
            _write_journal(state_dir, journal)
            _copy_tree_verified(source, stage, expected)
            journal["phase"] = "staged_verified"
            _write_journal(state_dir, journal)
            os.rename(stage, target)  # same destination volume: atomic directory rename
            journal["phase"] = "target_ready"
            _write_journal(state_dir, journal)
            os.rename(source, backup)  # same source volume; retain original for rollback
            journal["phase"] = "source_backed_up"
            _write_journal(state_dir, journal)
            create_junction(source, target)
            if not is_junction(source) or junction_target(source) != target.resolve(strict=True):
                raise SafetyError("junction verification failed")
            journal["phase"] = "committed"
            journal["committed_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            _write_journal(state_dir, journal)
        except Exception:
            # Restore the original path whenever it is absent; never delete a valid copy.
            _remove_exact_junction(source, target)
            if not source.exists() and not source.is_symlink() and not is_junction(source) and backup.exists():
                os.rename(backup, source)
            raise
        return journal
    finally:
        _release_lock(lock)


def _matching_junction(journal: dict[str, Any]) -> bool:
    source = Path(journal["source"])
    target = Path(journal["target"])
    try:
        _real_directory(target, label="journal target")
        _local_drive(target, label="journal target")
        return is_junction(source) and junction_target(source) == target.resolve(strict=True)
    except (OSError, ValueError, SafetyError):
        return False


def _remove_exact_junction(source: Path, target: Path) -> bool:
    """Remove only a junction that resolves to the recorded target."""
    if not is_junction(source):
        return False
    try:
        actual = junction_target(source)
        recorded = target.resolve(strict=False)
    except (OSError, ValueError):
        return False
    if actual != recorded:
        return False
    remove_junction(source)
    return True


def _rollback_unlocked(txid: str, state_dir: Path) -> dict[str, Any]:
    journal = load_journal(state_dir, txid)
    if journal["phase"] not in {"committed", "finalized"}:
        raise SafetyError(f"transaction is not committed (phase={journal['phase']})")
    source, backup, target = (Path(journal[k]) for k in ("source", "backup", "target"))
    if not _matching_junction(journal):
        raise SafetyError("source path is not the exact recorded junction; refusing rollback")
    if backup.exists():
        _real_directory(backup, label="backup")
        if snapshot_tree(backup, hash_files=True).tree_sha256 != journal["manifest_sha256"]:
            raise SafetyError("retained backup does not match the original manifest; refusing to restore an incomplete or changed tree")
        # Restore the exact pre-move tree, while keeping the relocated working copy on D:.
        remove_junction(source)
        os.rename(backup, source)
        journal["phase"] = "rolled_back"
        journal["rollback_note"] = f"relocated copy retained at {target}"
    else:
        # After explicit finalize, reconstruct the source from the verified live target.
        _real_directory(target, label="relocated target")
        _local_drive(source.parent, label="source")
        need = snapshot_tree(target, hash_files=False).total_bytes
        if shutil.disk_usage(source.parent).free < need + MIN_FREE_MARGIN:
            raise SafetyError("rollback after finalize needs enough free space to copy the target back")
        stage = source.parent / f".cachelift-restore-{journal['id']}"
        if stage.exists():
            raise SafetyError(f"restore staging path already exists: {stage}")
        expected = snapshot_tree(target, hash_files=True)
        _copy_tree_verified(target, stage, expected)
        remove_junction(source)
        os.rename(stage, source)
        journal["phase"] = "rolled_back_after_finalize"
        journal["rollback_note"] = f"relocated copy retained at {target}"
    journal["rolled_back_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    _write_journal(state_dir, journal)
    return journal


def rollback(txid: str, state_dir: Path) -> dict[str, Any]:
    journal = load_journal(state_dir, txid)
    lock = _acquire_lock(Path(state_dir), Path(journal["source"]))
    try:
        return _rollback_unlocked(txid, Path(state_dir))
    finally:
        _release_lock(lock)


def _finalize_unlocked(txid: str, state_dir: Path) -> dict[str, Any]:
    journal = load_journal(state_dir, txid)
    if journal["phase"] not in {"committed", "finalizing", "finalize_incomplete"}:
        raise SafetyError(f"only a committed transaction can be finalized (phase={journal['phase']})")
    if not _matching_junction(journal):
        raise SafetyError("source path is not the exact recorded junction; refusing to delete backup")
    backup = Path(journal["backup"])
    if backup.exists():
        _real_directory(backup, label="backup")
        if journal["phase"] == "committed":
            if snapshot_tree(backup, hash_files=True).tree_sha256 != journal["manifest_sha256"]:
                raise SafetyError("retained backup no longer matches the original manifest; refusing to finalize")
        else:
            snapshot_tree(backup, hash_files=False)  # refuse to recurse through reparse points
        journal["phase"] = "finalizing"
        _write_journal(state_dir, journal)
        try:
            shutil.rmtree(backup)
        except OSError as exc:
            journal["phase"] = "finalize_incomplete"
            journal["finalize_error"] = str(exc)
            _write_journal(state_dir, journal)
            raise SafetyError(f"backup cleanup incomplete; live junction remains valid: {exc}") from exc
    elif journal["phase"] == "committed":
        raise SafetyError("original backup is missing; refusing to treat the transaction as finalized")
    journal["phase"] = "finalized"
    journal["finalized_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    journal["warning"] = "rollback now requires copying the target back and enough free source-drive space"
    _write_journal(state_dir, journal)
    return journal


def finalize(txid: str, state_dir: Path) -> dict[str, Any]:
    journal = load_journal(state_dir, txid)
    lock = _acquire_lock(Path(state_dir), Path(journal["source"]))
    try:
        return _finalize_unlocked(txid, Path(state_dir))
    finally:
        _release_lock(lock)


def verify_transaction(txid: str, state_dir: Path) -> dict[str, Any]:
    journal = load_journal(state_dir, txid)
    source, target = Path(journal["source"]), Path(journal["target"])
    linked = _matching_junction(journal)
    try:
        _real_directory(target, label="target")
        target_ok = True
    except SafetyError:
        target_ok = False
    backup = Path(journal["backup"])
    backup_ok = backup.is_dir() if backup.exists() else journal["phase"] in {"finalized", "rolled_back_after_finalize"}
    result = {
        "id": txid,
        "phase": journal["phase"],
        "source_junction_matches": linked,
        "target_is_real_directory": target_ok,
        "original_backup_present": backup_ok,
        "verified": (linked and target_ok and backup_ok) if journal["phase"] in {"committed", "finalized"} else False,
    }
    return result


def _recover_unlocked(txid: str, state_dir: Path) -> dict[str, Any]:
    """Reconcile only unambiguous interrupted states; otherwise refuse to guess."""
    journal = load_journal(state_dir, txid)
    source, target, stage, backup = (Path(journal[k]) for k in ("source", "target", "stage", "backup"))
    if _matching_junction(journal):
        if journal["phase"] in {"finalize_incomplete", "finalizing", "finalize_retired"}:
            if not backup.exists() and journal["phase"] in {"finalize_incomplete", "finalizing"}:
                journal["phase"] = "finalized"
                journal["finalized_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            journal["recovery_note"] = "finalization was interrupted; retained the finalization state without treating the backup as rollback-safe"
            _write_journal(state_dir, journal)
            return journal
        if journal["phase"] not in {"committed", "finalized", "rolled_back", "rolled_back_after_finalize"}:
            journal["phase"] = "committed"
            journal["recovery_note"] = "exact recorded junction and target were observed; marked committed"
            _write_journal(state_dir, journal)
        return journal
    _remove_exact_junction(source, target)
    if not source.exists() and backup.is_dir() and not is_junction(backup):
        os.rename(backup, source)
        journal["phase"] = "recovered_original"
        journal["recovery_note"] = "source was absent; restored the retained original backup"
        _write_journal(state_dir, journal)
        return journal
    if source.is_dir() and not is_junction(source):
        try:
            intact = snapshot_tree(source, hash_files=True).tree_sha256 == journal.get("manifest_sha256")
        except SafetyError:
            intact = False
        if intact:
            journal["phase"] = "recovered_source_intact"
            journal["recovery_note"] = "source matches the recorded original manifest; no path mutation was needed"
            _write_journal(state_dir, journal)
            return journal
    raise SafetyError("state is ambiguous; no files changed. Inspect the journal and paths manually")


def recover(txid: str, state_dir: Path) -> dict[str, Any]:
    journal = load_journal(state_dir, txid)
    lock = _acquire_lock(Path(state_dir), Path(journal["source"]))
    try:
        return _recover_unlocked(txid, Path(state_dir))
    finally:
        _release_lock(lock)


def list_transactions(state_dir: Path) -> list[dict[str, Any]]:
    if not state_dir.exists():
        return []
    records = []
    for path in sorted(state_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("schema") == SCHEMA and data.get("id") == path.stem:
                records.append(data)
        except (OSError, json.JSONDecodeError):
            records.append({"id": path.stem, "phase": "unreadable", "journal": str(path)})
    return records
