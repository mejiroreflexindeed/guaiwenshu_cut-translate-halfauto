"""Portable desktop entry, resource registration and preservation of an existing data root."""
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from quick_roast import editable_glossary_path, prepare_root, save_glossary_entry
from quick_workbench import Workbench
from upgrade.config import APP_CONFIG_NAME, load_app_config
from upgrade.gui import cli_argv


class DesktopEntryTests(unittest.TestCase):
    def test_first_run_then_reopen_keeps_resources_glossary_and_config(self):
        with tempfile.TemporaryDirectory() as temp:
            root = (Path(temp) / "任务 数据").resolve()
            self.assertTrue(prepare_root(root))
            self.assertTrue((root / "exports").is_dir())
            config = (root / APP_CONFIG_NAME).read_bytes()
            desk = Workbench(root, Path(__file__))
            old = root / "first.bin"
            old.write_bytes(b"fixture model")
            desk.register_path("asr_model", old)
            resource_id, before = desk.resource_paths()["asr_model"]
            moved = root / "moved" / old.name
            moved.parent.mkdir()
            shutil.move(str(old), moved)
            desk.register_path("asr_model", moved)
            glossary = editable_glossary_path(root)
            save_glossary_entry(root, glossary, "テスト用語", "测试词")
            self.assertFalse(prepare_root(root))
            self.assertEqual(Path(load_app_config(root / APP_CONFIG_NAME)["data_root"]), root)
            self.assertEqual((root / APP_CONFIG_NAME).read_bytes(), config)
            self.assertIn("测试词", editable_glossary_path(root).read_text(encoding="utf-8"))
            self.assertEqual(desk.resource_paths()["asr_model"],
                             (resource_id, {**before, "absolute_path": str(moved)}))

    def test_frozen_window_runs_the_sibling_cli(self):
        with patch("sys.frozen", True, create=True), patch("sys.executable", str(Path("bundle") / "roast-gui.exe")):
            self.assertEqual(cli_argv("--help"), [str(Path("bundle") / "roast.exe"), "--help"])


if __name__ == "__main__":
    unittest.main()
