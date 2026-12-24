import tempfile
import unittest
from pathlib import Path

from project_workflows import (
    detect_javascript_packages, detect_python_import_packages,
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

    def test_generated_manifests_are_persisted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            req = persist_detected_manifest(root, "python", ["requests", "Pillow"])
            self.assertEqual(set(req.read_text().splitlines()), {"requests", "Pillow"})
            package = persist_detected_manifest(root, "javascript", ["axios"])
            self.assertIn('"axios": "*"', package.read_text())


if __name__ == "__main__":
    unittest.main()
