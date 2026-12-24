import tempfile
import unittest
from pathlib import Path

from project_workflows import (
    detect_javascript_packages, detect_python_import_packages, manifest_declared_packages,
    entrypoint_candidates, persist_detected_manifest, resolve_entrypoint,
    validate_project_name,
)


class ProjectWorkflowTests(unittest.TestCase):
    def test_project_name_validation(self):
        self.assertEqual(validate_project_name("my_bot-2"), "my_bot-2")
        for value in ("", "../bad", "bad name", ".hidden", "x" * 41):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_project_name(value)

    def test_entrypoint_selection_is_nested_and_safe(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / "src" / "bot.py").write_text("print('ok')", encoding="utf-8")
            (root / "node_modules").mkdir()
            (root / "node_modules" / "ignored.js").write_text("", encoding="utf-8")
            self.assertEqual(entrypoint_candidates(root), ["src/bot.py"])
            self.assertEqual(resolve_entrypoint(root, "src/bot.py"), root / "src" / "bot.py")
            with self.assertRaises(ValueError):
                resolve_entrypoint(root, "../outside.py")

    def test_python_import_detection_skips_stdlib_and_maps_common_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "main.py").write_text("import os, requests\nfrom PIL import Image\nimport yaml\n", encoding="utf-8")
            self.assertEqual(detect_python_import_packages(root), ["Pillow", "PyYAML", "requests"])

    def test_javascript_import_detection_skips_core_and_local_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "index.js").write_text(
                "const fs=require('fs'); const x=require('axios'); import y from '@scope/pkg'; require('./local');",
                encoding="utf-8",
            )
            self.assertEqual(detect_javascript_packages(root), ["@scope/pkg", "axios"])

    def test_existing_python_versions_are_not_duplicated(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            requirements = root / "requirements.txt"
            requirements.write_text("requests==2.32.0\n", encoding="utf-8")
            persist_detected_manifest(root, "python", ["requests", "Pillow"])
            lines = requirements.read_text(encoding="utf-8").splitlines()
            self.assertIn("requests==2.32.0", lines)
            self.assertIn("Pillow", lines)
            self.assertEqual(sum(line.startswith("requests") for line in lines), 1)

    def test_pyproject_imports_use_a_separate_extra_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pyproject.toml").write_text(
                '[project]\nname = "sample"\ndependencies = ["fastapi>=0.100"]\n',
                encoding="utf-8",
            )
            self.assertIn("fastapi", manifest_declared_packages(root, "python"))
            extra = persist_detected_manifest(root, "python", ["fastapi", "requests"])
            self.assertEqual(extra.name, "aadi-imports.txt")
            self.assertEqual(extra.read_text(encoding="utf-8").splitlines(), ["requests"])

    def test_existing_node_dependencies_are_not_duplicated(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = root / "package.json"
            package.write_text('{"dependencies":{"axios":"^1.0.0"}}', encoding="utf-8")
            persist_detected_manifest(root, "javascript", ["axios", "lodash"])
            data = __import__("json").loads(package.read_text(encoding="utf-8"))
            self.assertEqual(data["dependencies"]["axios"], "^1.0.0")
            self.assertEqual(data["dependencies"]["lodash"], "*")

    def test_generated_manifests_are_persisted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            req = persist_detected_manifest(root, "python", ["requests", "Pillow"])
            self.assertEqual(set(req.read_text().splitlines()), {"requests", "Pillow"})
            package = persist_detected_manifest(root, "javascript", ["axios"])
            self.assertIn('"axios": "*"', package.read_text())


if __name__ == "__main__":
    unittest.main()
