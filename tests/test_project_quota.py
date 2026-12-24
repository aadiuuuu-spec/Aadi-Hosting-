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
        with patch.object(host_bot.subprocess, "run") as run:
            path = host_bot.project_data_dir("abcdef123456")
        self.assertEqual(path, host_bot.PROJECT_DATA_DIR / "abcdef123456")
        run.assert_called_once_with(
            ["sudo", "-n", host_bot.PROJECT_QUOTA_HELPER, "abcdef123456"],
            capture_output=True, text=True, timeout=20, check=False,
        )

    def test_invalid_project_id_never_calls_quota_helper(self):
        with patch.object(host_bot.subprocess, "run") as run:
            with self.assertRaises(ValueError):
                host_bot.project_data_dir("../escape")
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
