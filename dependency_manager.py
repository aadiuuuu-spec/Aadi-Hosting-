import os
import re
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

MAX_MANUAL_PACKAGES = 20
MAX_DEPENDENCY_BYTES = 200 * 1024 * 1024
PACKAGE_SPEC = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*(?:\\[[A-Za-z0-9._,-]+\\])?(?:[<>=!~]{1,2}[A-Za-z0-9.*+!_-]+)?$")
NPM_SPEC = re.compile(r"^(?:@[A-Za-z0-9._-]+/)?[A-Za-z0-9._-]+(?:@[A-Za-z0-9.*+_~^!=-]+)?$")


def validate_packages(language, packages):
    if language not in {"python", "javascript"}:
        raise ValueError("Unsupported project language.")
    if len(packages) > MAX_MANUAL_PACKAGES:
        raise ValueError(f"Choose no more than {MAX_MANUAL_PACKAGES} packages per request.")
    pattern = PACKAGE_SPEC if language == "python" else NPM_SPEC
    cleaned = []
    for package in packages:
        value = package.strip()
        if not value or len(value) > 120 or not pattern.fullmatch(value):
            raise ValueError(f"Invalid package specification: {value[:60]}")
        cleaned.append(value)
    if len(set(cleaned)) != len(cleaned):
        raise ValueError("Remove duplicate package names.")
    return cleaned


def _docker(args, timeout):
    return subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _size_bytes(root):
    return sum(p.stat().st_size for p in root.rglob("*") if p.is_file())


def install_project_dependencies(project_id, project_path, language, data_dir, packages=(), project_root=None):
    """Build dependencies in a disposable, resource-limited container.

    The project is mounted read-only. Only a fresh staging dependency directory
    is writable. No bot token, Docker socket, or host application files are
    mounted into the build container.
    """
    project_path = Path(project_path).resolve()
    data_dir = Path(data_dir).resolve()
    if not project_path.is_file() or language not in {"python", "javascript"}:
        raise ValueError("Project entry point or language is invalid.")

    safe_packages = validate_packages(language, list(packages))
    project_root = Path(project_root).resolve() if project_root is not None else project_path.parent
    if not project_root.is_dir() or project_path != project_root and project_root not in project_path.parents:
        raise ValueError("Project root does not contain the entry point.")
    dependency_root = data_dir / "dependencies"
    dependency_root.mkdir(parents=True, exist_ok=True)
    final_dir = dependency_root / str(project_id)
    stage_dir = dependency_root / f".{project_id}.{uuid.uuid4().hex}.staging"
    stage_dir.mkdir(mode=0o700)

    if language == "python":
        image = "python:3.12-alpine"
        requirements = project_root / "requirements.txt"
        pyproject = project_root / "pyproject.toml"
        if not safe_packages and not requirements.is_file() and not pyproject.is_file():
            shutil.rmtree(stage_dir, ignore_errors=True)
            raise ValueError("No requirements.txt or pyproject.toml found. Add a manifest or specify packages.")
        command = ["python", "-m", "pip", "install", "--disable-pip-version-check",
                   "--no-cache-dir", "--target", "/deps"]
        if requirements.is_file():
            command += ["-r", "/src/requirements.txt"]
        elif pyproject.is_file():
            command += ["/src"]
        command += safe_packages
    else:
        image = "node:22-alpine"
        package_json = project_root / "package.json"
        if not safe_packages and not package_json.is_file():
            shutil.rmtree(stage_dir, ignore_errors=True)
            raise ValueError("No package.json found. Add a manifest or specify packages.")
        if package_json.is_file():
            shutil.copy2(package_json, stage_dir / "package.json")
            lock = project_root / "package-lock.json"
            if lock.is_file():
                shutil.copy2(lock, stage_dir / "package-lock.json")
        command = ["npm", "install", "--prefix", "/deps", "--no-audit", "--no-fund"]
        if not package_json.is_file():
            command += ["--no-save"]
        command += safe_packages

    try:
        inspect = _docker(["image", "inspect", image], timeout=15)
        if inspect.returncode != 0:
            pull = _docker(["pull", image], timeout=180)
            if pull.returncode != 0:
                raise RuntimeError((pull.stderr or pull.stdout)[-1200:] or "Could not download build image.")

        container_name = f"aadi-dep-build-{uuid.uuid4().hex[:12]}"
        args = [
            "run", "--rm", "--name", container_name,
            "--network", "bridge",
            "--memory", "512m", "--memory-swap", "512m",
            "--cpus", "1.0", "--pids-limit", "128",
            "--read-only", "--user", f"{os.getuid()}:{os.getgid()}",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--log-driver", "local", "--log-opt", "max-size=2m", "--log-opt", "max-file=1",
            "--tmpfs", "/tmp:rw,nosuid,size=128m",
            "--tmpfs", "/home/builder:rw,nosuid,size=16m",
            "-e", "HOME=/home/builder",
            "-v", f"{project_root}:/src:ro",
            "-v", f"{stage_dir}:/deps:rw",
            image, *command,
        ]
        result = _docker(args, timeout=600)
        output = ((result.stdout or "") + "\n" + (result.stderr or "")).strip()
        if result.returncode != 0:
            raise RuntimeError(output[-3500:] or "Dependency installation failed.")
        total = _size_bytes(stage_dir)
        if total > MAX_DEPENDENCY_BYTES:
            raise RuntimeError("Installed dependencies exceed the 200 MB project limit.")
        if language == "javascript":
            node_mountpoint = project_root / "node_modules"
            if node_mountpoint.is_symlink():
                raise RuntimeError("Project node_modules path must not be a symlink.")
            if node_mountpoint.exists() and (not node_mountpoint.is_dir() or any(node_mountpoint.iterdir())):
                raise RuntimeError("Remove the existing non-empty node_modules directory before installing packages.")
            node_mountpoint.mkdir(exist_ok=True)
        if final_dir.exists():
            shutil.rmtree(final_dir)
        stage_dir.rename(final_dir)
        return f"Dependencies installed successfully ({total // (1024 * 1024)} MB).\n{output[-2500:]}"
    except subprocess.TimeoutExpired:
        raise RuntimeError("Dependency build timed out after 10 minutes.")
    finally:
        if stage_dir.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)
