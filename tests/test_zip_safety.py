import io
import os
import tempfile
import unittest
from unittest.mock import patch
import zipfile
from pathlib import Path

_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault("BOT_TOKEN", "123456:TEST_TOKEN")
os.environ.setdefault("ADMIN_ID", "1")
os.environ["DATA_DIR"] = _TMP.name

import bot as host_bot


class ZipProjectValidationTests(unittest.TestCase):
    def make_zip(self, files):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, content in files:
                archive.writestr(name, content)
        return stream.getvalue()

    def test_project_data_directory_is_persistent_and_private(self):
        project_id = "abcdef123456"
        success = type("Result", (), {"returncode": 0, "stderr": "", "stdout": ""})()
        with patch.object(host_bot.subprocess, "run", return_value=success) as run:
            first = host_bot.project_data_dir(project_id)
            second = host_bot.project_data_dir(project_id)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(first, second)
        self.assertEqual(first.parent, host_bot.PROJECT_DATA_DIR)
        self.assertTrue(first.is_dir())
        self.assertEqual(first.stat().st_mode & 0o777, 0o700)

    def test_project_data_directory_rejects_invalid_ids(self):
        with self.assertRaises(ValueError):
            host_bot.project_data_dir("../outside")

    def test_valid_project_extracts_main_file_and_supporting_files(self):
        request_id = "testvalid001"
        main, language = host_bot.extract_zip_project(
            self.make_zip([("main.py", "print('ok')"), ("config/settings.json", "{}")]),
            request_id,
        )
        self.assertEqual(language, "python")
        self.assertEqual(main.read_text(), "print('ok')")
        self.assertEqual((main.parent / "config/settings.json").read_text(), "{}")


    def test_nested_entry_point_is_preserved(self):
        main, language = host_bot.extract_zip_project(
            self.make_zip([("src/main.py", "import helper"), ("src/helper.py", "VALUE = 1")]),
            "testnested001",
        )
        self.assertEqual(language, "python")
        self.assertEqual(main.relative_to(main.parents[1]).as_posix(), "src/main.py")
        self.assertTrue((main.parent / "helper.py").is_file())

    def test_rejects_path_traversal(self):
        with self.assertRaises(ValueError):
            host_bot.extract_zip_project(
                self.make_zip([("../escape.py", "print('bad')"), ("main.py", "print('ok')")]),
                "testtraversal1",
            )
        self.assertFalse((Path(host_bot.UPLOAD_DIR) / "escape.py").exists())

    def test_rejects_ambiguous_entry_points(self):
        with self.assertRaises(ValueError):
            host_bot.extract_zip_project(
                self.make_zip([("first.py", "pass"), ("second.py", "pass")]),
                "testambiguous1",
            )


    def test_rejects_symlink_entries(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            link = zipfile.ZipInfo("link.py")
            link.create_system = 3
            link.external_attr = (0o120777 << 16)
            archive.writestr(link, "target.py")
            archive.writestr("main.py", "pass")
        with self.assertRaises(ValueError):
            host_bot.extract_zip_project(stream.getvalue(), "testsymlink01")

    def test_rejects_high_compression_ratio(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("main.py", "A" * 500_000)
        with self.assertRaises(ValueError):
            host_bot.extract_zip_project(stream.getvalue(), "testratio001")

    def test_rejects_too_many_files(self):
        files = [(f"file{i}.txt", "x") for i in range(host_bot.MAX_PROJECT_FILES + 1)]
        with self.assertRaises(ValueError):
            host_bot.extract_zip_project(self.make_zip(files), "testmanyfiles1")


if __name__ == "__main__":
    unittest.main()
