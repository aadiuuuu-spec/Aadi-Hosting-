import tempfile
import unittest
from pathlib import Path

from dependency_manager import install_project_dependencies, validate_packages


class DependencyValidationTests(unittest.TestCase):
    def test_accepts_python_package_versions(self):
        self.assertEqual(
            validate_packages("python", ["requests>=2.31", "python-telegram-bot"]),
            ["requests>=2.31", "python-telegram-bot"],
        )

    def test_accepts_python_extras(self):
        self.assertEqual(validate_packages("python", ["uvicorn[standard]>=0.30"]), ["uvicorn[standard]>=0.30"])

    def test_accepts_scoped_npm_packages(self):
        self.assertEqual(
            validate_packages("javascript", ["telegraf", "@types/node", "discord.js@^14.0.0"]),
            ["telegraf", "@types/node", "discord.js@^14.0.0"],
        )

    def test_rejects_shell_metacharacters(self):
        with self.assertRaises(ValueError):
            validate_packages("python", ["requests;rm -rf /"])

    def test_rejects_more_than_twenty_packages(self):
        with self.assertRaises(ValueError):
            validate_packages("python", [f"package{i}" for i in range(21)])


    def test_rejects_unsafe_project_id_before_docker(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory) / "main.py"
            project.write_text("print('ok')", encoding="utf-8")
            with self.assertRaises(ValueError):
                install_project_dependencies("../outside", project, "python", directory, ["requests"])

    def test_rejects_unknown_language(self):
        with self.assertRaises(ValueError):
            validate_packages("ruby", ["rails"])


if __name__ == "__main__":
    unittest.main()
