from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cachelift import core
from cachelift.cli import run
from cachelift.core import SafetyError, apply_move, finalize, make_plan, recover, rollback, snapshot_tree, verify_transaction
from cachelift.junctions import create_junction, is_junction, junction_target


@unittest.skipUnless(os.name == "nt", "filesystem relocation is Windows-only")
class WindowsTransactionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.src_tmp = tempfile.TemporaryDirectory(prefix="cachelift-src-", dir=str(Path.home()))
        # Keep temporary transaction data beside the checkout instead of relying on
        # a developer-specific absolute path that may not exist on CI runners.
        test_root = Path(__file__).resolve().parents[1]
        self.dst_tmp = tempfile.TemporaryDirectory(prefix="cachelift-dst-", dir=str(test_root))
        self.state_tmp = tempfile.TemporaryDirectory(prefix="cachelift-state-", dir=str(test_root))
        self.source_root = Path(self.src_tmp.name)
        self.destination_root = Path(self.dst_tmp.name)
        self.state_dir = Path(self.state_tmp.name)
        self.source = self.source_root / "开发 cache"
        self.source.mkdir()
        (self.source / "sub dir").mkdir()
        (self.source / "empty").mkdir()
        (self.source / "README – пример.txt").write_bytes("hello cache\n".encode("utf-8"))
        (self.source / "sub dir" / "blob.bin").write_bytes(bytes(range(256)) * 80)

    def tearDown(self) -> None:
        # TemporaryDirectory handles ordinary directories; explicitly remove junctions first.
        if self.source.exists() and is_junction(self.source):
            os.rmdir(self.source)
        for child in self.destination_root.iterdir():
            if is_junction(child):
                os.rmdir(child)
        self.src_tmp.cleanup()
        self.dst_tmp.cleanup()
        self.state_tmp.cleanup()

    def test_transaction_temp_directories_are_checkout_local(self) -> None:
        test_root = Path(__file__).resolve().parents[1]
        self.assertEqual(self.destination_root.parent, test_root)
        self.assertEqual(self.state_dir.parent, test_root)

    def test_snapshot_is_stable_and_counts_empty_directories(self) -> None:
        first = snapshot_tree(self.source)
        second = snapshot_tree(self.source)
        self.assertEqual(first.tree_sha256, second.tree_sha256)
        self.assertEqual(first.file_count, 2)
        self.assertEqual(first.total_bytes, len("hello cache\n".encode("utf-8")) + 256 * 80)
        self.assertIn("empty", {e.relative_path for e in first.entries})

    def test_junction_is_detected_and_points_to_target(self) -> None:
        target = self.destination_root / "junction target"
        target.mkdir()
        link = self.source_root / "junction link"
        create_junction(link, target)
        try:
            self.assertTrue(is_junction(link))
            self.assertEqual(junction_target(link), target.resolve())
            with self.assertRaises(SafetyError):
                snapshot_tree(link)
        finally:
            if is_junction(link):
                os.rmdir(link)

    def test_move_verify_and_rollback_restore_original_and_keep_target(self) -> None:
        before = snapshot_tree(self.source)
        journal = apply_move(self.source, self.destination_root, self.state_dir)
        self.assertEqual(journal["phase"], "committed")
        self.assertTrue(is_junction(self.source))
        self.assertEqual(junction_target(self.source), Path(journal["target"]).resolve())
        self.assertTrue(verify_transaction(journal["id"], self.state_dir)["verified"])
        result = rollback(journal["id"], self.state_dir)
        self.assertEqual(result["phase"], "rolled_back")
        self.assertFalse(is_junction(self.source))
        self.assertEqual(snapshot_tree(self.source).tree_sha256, before.tree_sha256)
        self.assertTrue(Path(journal["target"]).is_dir())

    def test_finalize_then_rollback_reconstructs_source(self) -> None:
        journal = apply_move(self.source, self.destination_root, self.state_dir)
        finalize(journal["id"], self.state_dir)
        self.assertEqual(verify_transaction(journal["id"], self.state_dir)["phase"], "finalized")
        self.assertFalse(Path(journal["backup"]).exists())
        result = rollback(journal["id"], self.state_dir)
        self.assertEqual(result["phase"], "rolled_back_after_finalize")
        self.assertFalse(is_junction(self.source))
        self.assertEqual(snapshot_tree(self.source).tree_sha256, journal["manifest_sha256"])

    def test_failed_junction_creation_restores_original_path(self) -> None:
        before = snapshot_tree(self.source)
        with mock.patch.object(core, "create_junction", side_effect=OSError("injected failure")):
            with self.assertRaises(OSError):
                apply_move(self.source, self.destination_root, self.state_dir)
        self.assertTrue(self.source.is_dir())
        self.assertFalse(is_junction(self.source))
        self.assertEqual(snapshot_tree(self.source).tree_sha256, before.tree_sha256)

    def test_changed_source_after_snapshot_is_not_copied_as_valid(self) -> None:
        expected = snapshot_tree(self.source, hash_files=True)
        (self.source / "README – пример.txt").write_text("changed", encoding="utf-8")
        stage = self.destination_root / "stage"
        with self.assertRaises(SafetyError):
            core._copy_tree_verified(self.source, stage, expected)
        self.assertTrue(self.source.is_dir())

    def test_plan_is_read_only_and_rejects_same_drive_or_overlap(self) -> None:
        before = snapshot_tree(self.source).tree_sha256
        plan = make_plan(self.source, self.destination_root)
        self.assertTrue(plan["dry_run"])
        self.assertEqual(snapshot_tree(self.source).tree_sha256, before)
        with self.assertRaises(SafetyError):
            make_plan(self.source, self.source_root)
        with self.assertRaises(SafetyError):
            make_plan(self.source, self.source / "sub dir")

    def test_cli_requires_explicit_confirmation_before_move(self) -> None:
        before = snapshot_tree(self.source).tree_sha256
        status = run(["move", str(self.source), "--to", str(self.destination_root), "--state-dir", str(self.state_dir)])
        self.assertEqual(status, 2)
        self.assertFalse(is_junction(self.source))
        self.assertEqual(snapshot_tree(self.source).tree_sha256, before)

    def test_recover_restores_original_if_interrupted_after_backup_rename(self) -> None:
        before = snapshot_tree(self.source)
        with mock.patch.object(core, "create_junction", side_effect=OSError("simulated interruption")):
            with self.assertRaises(OSError):
                apply_move(self.source, self.destination_root, self.state_dir)
        # The regular error handler restored it already; this checks recovery is conservative.
        journals = core.list_transactions(self.state_dir)
        self.assertEqual(len(journals), 1)
        recovered = recover(journals[0]["id"], self.state_dir)
        self.assertEqual(recovered["phase"], "recovered_source_intact")
        self.assertEqual(snapshot_tree(self.source).tree_sha256, before.tree_sha256)

    def test_partial_finalize_is_never_misclassified_as_a_safe_backup(self) -> None:
        journal = apply_move(self.source, self.destination_root, self.state_dir)
        backup = Path(journal["backup"])
        real_rmtree = core.shutil.rmtree

        def remove_one_then_fail(path: Path) -> None:
            first_file = next(p for p in Path(path).rglob("*") if p.is_file())
            first_file.unlink()
            raise PermissionError("injected partial deletion")

        with mock.patch.object(core.shutil, "rmtree", side_effect=remove_one_then_fail):
            with self.assertRaises(SafetyError):
                finalize(journal["id"], self.state_dir)
        recovered = recover(journal["id"], self.state_dir)
        self.assertEqual(recovered["phase"], "finalize_incomplete")
        self.assertTrue(is_junction(self.source))
        with self.assertRaises(SafetyError):
            rollback(journal["id"], self.state_dir)
        # Explicitly retrying finalize may remove the known remainder; no truncated
        # backup is ever restored to the original path.
        with mock.patch.object(core.shutil, "rmtree", side_effect=real_rmtree):
            done = finalize(journal["id"], self.state_dir)
        self.assertEqual(done["phase"], "finalized")
        self.assertFalse(backup.exists())

    def test_journal_path_tampering_is_rejected_before_finalize(self) -> None:
        journal = apply_move(self.source, self.destination_root, self.state_dir)
        victim = self.source_root / "victim"
        victim.mkdir()
        (victim / "keep.txt").write_text("keep", encoding="utf-8")
        journal_path = self.state_dir / f"{journal['id']}.json"
        data = json.loads(journal_path.read_text(encoding="utf-8"))
        data["backup"] = str(victim)
        journal_path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(SafetyError):
            finalize(journal["id"], self.state_dir)
        self.assertTrue((victim / "keep.txt").exists())

    def test_lifecycle_lock_prevents_concurrent_mutation(self) -> None:
        journal = apply_move(self.source, self.destination_root, self.state_dir)
        lock = core._acquire_lock(self.state_dir, self.source)
        try:
            with self.assertRaises(SafetyError):
                rollback(journal["id"], self.state_dir)
        finally:
            core._release_lock(lock)
        self.assertTrue(is_junction(self.source))

    def test_verify_rejects_a_junction_substituted_for_the_target(self) -> None:
        journal = apply_move(self.source, self.destination_root, self.state_dir)
        target = Path(journal["target"])
        alternate = self.destination_root / "alternate"
        alternate.mkdir()
        import cachelift.junctions as junctions
        # Move the verified target aside, then install a junction at its old path.
        moved = self.destination_root / "target-moved"
        os.rename(target, moved)
        junctions.create_junction(target, alternate)
        result = verify_transaction(journal["id"], self.state_dir)
        self.assertFalse(result["verified"])
        self.assertFalse(result["target_is_real_directory"])


if __name__ == "__main__":
    unittest.main()
