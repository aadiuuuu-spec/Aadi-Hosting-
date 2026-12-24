import tempfile
import unittest
from pathlib import Path
from pathlib import Path

from dependency_manager import (
    _promote_stage,
    _size_bytes,
    dependency_manifests,
    has_dependency_manifest,
    install_project_dependencies,
    validate_packages,
)


class DependencyValidationTests(unittest.TestCase):
    def test_detects_python_requirements_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            manifest = Path(directory) / "requirements.txt"
            manifest.write_text("requests", encoding="utf-8")
            self.assertEqual(dependency_manifests(directory, "python"), (manifest,))
            self.assertTrue(has_dependency_manifest(directory, "python"))

    def test_detects_node_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            manifest = Path(directory) / "package.json"
            manifest.write_text('{"dependencies":{}}', encoding="utf-8")
            self.assertEqual(dependency_manifests(directory, "javascript"), (manifest,))
            self.assertTrue(has_dependency_manifest(directory, "javascript"))

    def test_no_manifest_returns_false(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertFalse(has_dependency_manifest(directory, "python"))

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


class DependencyOutputSafetyTests(unittest.TestCase):
    def test_size_check_counts_regular_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "nested").mkdir()
            (root / "nested" / "package.bin").write_bytes(b"12345")
            self.assertEqual(_size_bytes(root), 5)

    def test_size_check_rejects_output_over_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "package.bin").write_bytes(b"12345")
            with self.assertRaisesRegex(RuntimeError, "200 MB"):
                _size_bytes(root, max_bytes=4)

    def test_size_check_rejects_symbolic_links(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "deps"
            root.mkdir()
            outside = Path(directory) / "outside"
            outside.write_text("must not be followed", encoding="utf-8")
            (root / "escape").symlink_to(outside)
            with self.assertRaisesRegex(RuntimeError, "symbolic link"):
                _size_bytes(root)

    def test_promotes_new_build_and_replaces_previous_tree(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            final = root / "project"
            stage = root / ".project.staging"
            final.mkdir()
            (final / "old.txt").write_text("old", encoding="utf-8")
            stage.mkdir()
            (stage / "new.txt").write_text("new", encoding="utf-8")
            _promote_stage(stage, final)
            self.assertFalse((final / "old.txt").exists())
            self.assertEqual((final / "new.txt").read_text(encoding="utf-8"), "new")
            self.assertFalse(stage.exists())


if __name__ == "__main__":
    unittest.main()
