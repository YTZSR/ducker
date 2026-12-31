from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from ducker.paths import data_path, storage_dir
from ducker.data_loader.store import Store


class PathTests(TestCase):
    def test_local_storage_configuration(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(storage_dir(root), root / "data")
            config = root / ".ducker-data-dir"
            config.write_text(str(root / "external") + "\n", encoding="utf-8-sig")
            self.assertEqual(storage_dir(root), root / "external")
            config.write_text("relative", encoding="utf-8")
            with self.assertRaises(ValueError):
                storage_dir(root)

    def test_old_data_paths_follow_storage(self):
        with TemporaryDirectory() as tmp, patch("ducker.paths.DATA_DIR", Path(tmp)):
            self.assertEqual(data_path("data/push"), Path(tmp) / "push")
            self.assertEqual(data_path("other/file"), Path("other/file"))
            self.assertEqual(data_path(tmp), Path(tmp))
            with Store("data/test.sqlite3"):
                self.assertTrue((Path(tmp) / "test.sqlite3").is_file())
