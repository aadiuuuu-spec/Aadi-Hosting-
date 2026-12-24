import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault("BOT_TOKEN", "123456:TEST_TOKEN")
os.environ.setdefault("ADMIN_ID", "1")
os.environ["DATA_DIR"] = _TMP.name

import bot as host_bot


class ProjectQuotaTests(unittest.TestCase):
    def test_project_data_dir_applies_hard_quota_before_returning(self):
        success = type("Result", (), {"returncode": 0, "stderr": "", "stdout": ""})()
        with patch.object(host_bot.subprocess, "run", return_value=success) as run:
            path = host_bot.project_data_dir("abcdef123456")
        self.assertEqual(path, host_bot.PROJECT_DATA_DIR / "abcdef123456")
        run.assert_called_once_with(
            ["sudo", "-n", host_bot.PROJECT_QUOTA_HELPER, "abcdef123456"],
            capture_output=True, text=True, timeout=20, check=False,
        )

    def test_quota_failure_fails_closed_and_preserves_existing_data(self):
        path = host_bot.PROJECT_DATA_DIR / "abcdef123456"
        path.mkdir(parents=True, exist_ok=True)
        marker = path / "keep.db"
        marker.write_text("preserve", encoding="utf-8")
        failed = type("Result", (), {"returncode": 1, "stderr": "quota unavailable", "stdout": ""})()
        with patch.object(host_bot.subprocess, "run", return_value=failed):
            with self.assertRaisesRegex(RuntimeError, "Could not enforce"):
                host_bot.project_data_dir("abcdef123456")
        self.assertEqual(marker.read_text(encoding="utf-8"), "preserve")

    def test_invalid_project_id_never_calls_quota_helper(self):
        with patch.object(host_bot.subprocess, "run") as run:
            with self.assertRaises(ValueError):
                host_bot.project_data_dir("../escape")
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
