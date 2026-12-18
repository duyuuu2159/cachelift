from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from cachelift.core import SafetyError, snapshot_tree


class SnapshotTests(unittest.TestCase):
    def test_rejects_missing_root(self) -> None:
        with TemporaryDirectory() as tmp:
            with self.assertRaises(SafetyError):
                snapshot_tree(Path(tmp) / "missing")

    def test_manifest_changes_when_content_changes(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            file = root / "one.txt"
            file.write_text("one", encoding="utf-8")
            first = snapshot_tree(root)
            file.write_text("two", encoding="utf-8")
            second = snapshot_tree(root)
            self.assertNotEqual(first.tree_sha256, second.tree_sha256)


if __name__ == "__main__":
    unittest.main()
