import io
import os
import tempfile
import unittest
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

    def test_valid_project_extracts_main_file_and_supporting_files(self):
        request_id = "testvalid001"
        main, language = host_bot.extract_zip_project(
            self.make_zip([("main.py", "print('ok')"), ("config/settings.json", "{}")]),
            request_id,
        )
        self.assertEqual(language, "python")
        self.assertEqual(main.read_text(), "print('ok')")
        self.assertEqual((main.parent / "config/settings.json").read_text(), "{}")

    def test_rejects_path_traversal(self):
        with self.assertRaises(ValueError):
            host_bot.extract_zip_project(
                self.make_zip([("../escape.py", "print('bad')"), ("main.py", "print('ok')")]),
                "testtraversal1",
            )
        self.assertFalse((Path(host_bot.UPLOAD_DIR).parent / "escape.py").exists())

    def test_rejects_ambiguous_entry_points(self):
        with self.assertRaises(ValueError):
            host_bot.extract_zip_project(
                self.make_zip([("first.py", "pass"), ("second.py", "pass")]),
                "testambiguous1",
            )

    def test_rejects_too_many_files(self):
        files = [(f"file{i}.txt", "x") for i in range(host_bot.MAX_PROJECT_FILES + 1)]
        with self.assertRaises(ValueError):
            host_bot.extract_zip_project(self.make_zip(files), "testmanyfiles1")


if __name__ == "__main__":
    unittest.main()
