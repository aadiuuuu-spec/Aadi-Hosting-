"""Safe project metadata and static dependency discovery helpers.

These helpers never execute uploaded code. Package installation is delegated to
`dependency_manager`, which builds dependencies in a disposable Docker container.
"""
from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path, PurePosixPath

_PROJECT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")
_PYTHON_ALIASES = {
    "PIL": "Pillow",
    "cv2": "opencv-python-headless",
    "yaml": "PyYAML",
    "bs4": "beautifulsoup4",
    "sklearn": "scikit-learn",
    "telegram": "python-telegram-bot",
    "telebot": "pyTelegramBotAPI",
    "dotenv": "python-dotenv",
    "Crypto": "pycryptodome",
    "dateutil": "python-dateutil",
    "OpenSSL": "pyOpenSSL",
    "magic": "python-magic",
    "gi": "PyGObject",
}
_NODE_BUILTINS = {
    "assert", "async_hooks", "buffer", "child_process", "cluster", "console",
    "constants", "crypto", "dgram", "diagnostics_channel", "dns", "domain",
    "events", "fs", "http", "http2", "https", "module", "net", "os",
    "path", "perf_hooks", "process", "punycode", "querystring", "readline",
    "repl", "stream", "string_decoder", "sys", "timers", "tls", "trace_events",
    "tty", "url", "util", "v8", "vm", "wasi", "worker_threads", "zlib",
}
_JS_IMPORT = re.compile(
    r"""(?:require\s*\(\s*|\bfrom\s*|\bimport\s*\()(['"])([^'"]+)\1"""
)


def validate_project_name(value: str) -> str:
    """Validate a stable, filesystem-independent display name."""
    name = (value or "").strip()
    if not _PROJECT_NAME.fullmatch(name):
        raise ValueError("Use 1–40 letters, numbers, underscores or hyphens; start with a letter or number.")
    return name


def entrypoint_candidates(project_root: str | Path) -> list[str]:
    """List safe relative Python/Node entry points without traversing symlinks."""
    root = Path(project_root).resolve()
    ignored = {".git", "__pycache__", "node_modules", ".venv", "venv"}
    found: list[str] = []
    for path in root.rglob("*"):
        if not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(root)
        if any(part in ignored or part.startswith(".") for part in relative.parts):
            continue
        if path.suffix.lower() in {".py", ".js"}:
            found.append(relative.as_posix())
    return sorted(found, key=lambda value: (value.count("/"), value.lower()))


def resolve_entrypoint(project_root: str | Path, relative_path: str) -> Path:
    """Resolve a selected entry point while rejecting traversal and symlinks."""
    root = Path(project_root).resolve()
    candidate = PurePosixPath((relative_path or "").replace("\\", "/"))
    if candidate.is_absolute() or not candidate.parts or any(part in {"", ".", ".."} for part in candidate.parts):
        raise ValueError("Invalid main-file path.")
    if candidate.suffix.lower() not in {".py", ".js"}:
        raise ValueError("Main file must be a .py or .js file.")
    path = root.joinpath(*candidate.parts)
    resolved = path.resolve()
    if root not in resolved.parents or not resolved.is_file() or path.is_symlink():
        raise ValueError("Selected main file is not a regular file inside this project.")
    return resolved


def detect_python_import_packages(project_root: str | Path) -> list[str]:
    """Statically discover third-party imports; no project code is imported or run."""
    root = Path(project_root).resolve()
    modules: set[str] = set()
    for source in root.rglob("*.py"):
        if any(part in {".git", "__pycache__", "node_modules", ".venv", "venv"} for part in source.parts):
            continue
        try:
            tree = ast.parse(source.read_text(encoding="utf-8", errors="ignore"))
        except (OSError, SyntaxError, ValueError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(alias.name.split(".", 1)[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                modules.add(node.module.split(".", 1)[0])
    packages: set[str] = set()
    for module in modules:
        if module in sys.stdlib_module_names:
            continue
        # A project-local module/package should not be sent to pip.
        if (root / f"{module}.py").exists() or (root / module / "__init__.py").exists():
            continue
        package = _PYTHON_ALIASES.get(module, module)
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]*", package):
            packages.add(package)
    return sorted(packages, key=str.lower)


def detect_javascript_packages(project_root: str | Path) -> list[str]:
    """Statically discover npm imports/requires; skip Node built-ins and local paths."""
    root = Path(project_root).resolve()
    packages: set[str] = set()
    for source in root.rglob("*.js"):
        if any(part in {".git", "__pycache__", "node_modules", ".venv", "venv"} for part in source.parts):
            continue
        try:
            content = source.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for _quote, raw in _JS_IMPORT.findall(content):
            raw = raw.strip()
            if not raw or raw.startswith((".", "/", "file:")) or raw.startswith("node:"):
                continue
            if raw.startswith("@"):
                parts = raw.split("/")
                package = "/".join(parts[:2]) if len(parts) >= 2 else raw
            else:
                package = raw.split("/", 1)[0]
            if package not in _NODE_BUILTINS and re.fullmatch(r"(?:@[A-Za-z0-9._-]+/)?[A-Za-z0-9._-]+", package):
                packages.add(package)
    return sorted(packages, key=str.lower)


def _normalized_package_name(value: str) -> str:
    return re.sub(r"[-_.]+", "-", value).lower()


def manifest_declared_packages(project_root: str | Path, language: str) -> set[str]:
    """Read package names already declared by the project's dependency manifests."""
    root = Path(project_root).resolve()
    declared: set[str] = set()
    if language == "python":
        requirements = root / "requirements.txt"
        if requirements.is_file():
            for line in requirements.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if not line or line.startswith(("#", "-", "http:", "https:", "git+")):
                    continue
                match = re.match(r"([A-Za-z0-9][A-Za-z0-9._-]*)", line)
                if match:
                    declared.add(_normalized_package_name(match.group(1)))
        pyproject = root / "pyproject.toml"
        if pyproject.is_file():
            try:
                import tomllib
                data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
                project = data.get("project", {})
                dependencies = list(project.get("dependencies", []))
                for group in project.get("optional-dependencies", {}).values():
                    dependencies.extend(group if isinstance(group, list) else [])
                poetry = data.get("tool", {}).get("poetry", {}).get("dependencies", {})
                dependencies.extend(poetry.keys() if isinstance(poetry, dict) else [])
                for spec in dependencies:
                    match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", str(spec))
                    if match:
                        declared.add(_normalized_package_name(match.group(1)))
            except (OSError, ValueError, TypeError):
                pass
        return declared
    if language == "javascript":
        package_json = root / "package.json"
        if package_json.is_file():
            try:
                data = json.loads(package_json.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    for field in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"):
                        values = data.get(field, {})
                        if isinstance(values, dict):
                            declared.update(str(name).lower() for name in values)
            except (OSError, ValueError):
                pass
        return declared
    raise ValueError("Unsupported project language.")


def persist_detected_manifest(project_root: str | Path, language: str, packages: list[str]) -> Path:
    """Persist statically detected packages without duplicating declared versions."""
    root = Path(project_root).resolve()
    declared = manifest_declared_packages(root, language)
    missing = [
        package for package in packages
        if _normalized_package_name(package) not in declared
        and re.fullmatch(r"(?:@[A-Za-z0-9._-]+/)?[A-Za-z0-9][A-Za-z0-9._+-]*", package)
    ]
    if language == "python":
        requirements = root / "requirements.txt"
        if requirements.is_file() or not (root / "pyproject.toml").is_file():
            path = requirements
        else:
            path = root / "aadi-imports.txt"
        existing = set()
        if path.is_file():
            existing = {line.strip() for line in path.read_text(encoding="utf-8", errors="ignore").splitlines()
                        if line.strip() and not line.lstrip().startswith("#")}
        path.write_text("\n".join(sorted(existing | set(missing), key=str.lower)) + "\n", encoding="utf-8")
        return path
    if language == "javascript":
        path = root / "package.json"
        data = {}
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("package.json must contain a JSON object.")
        data.setdefault("name", "aadi-host-project")
        data.setdefault("version", "1.0.0")
        deps = data.setdefault("dependencies", {})
        if not isinstance(deps, dict):
            raise ValueError("package.json dependencies must be an object.")
        for package in missing:
            deps.setdefault(package, "*")
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        return path
    raise ValueError("Unsupported project language.")
