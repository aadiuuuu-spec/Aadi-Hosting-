import os
import re
import shutil
import stat
import subprocess
import uuid
from pathlib import Path

MAX_MANUAL_PACKAGES = 20
MAX_DEPENDENCY_BYTES = 200 * 1024 * 1024
PACKAGE_SPEC = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*(?:\[[A-Za-z0-9._,-]+\])?(?:[<>=!~]{1,2}[A-Za-z0-9.*+!_-]+)?$")
NPM_SPEC = re.compile(r"^(?:@[A-Za-z0-9._-]+/)?[A-Za-z0-9._-]+(?:@[A-Za-z0-9.*+_~^!=-]+)?$")


def dependency_manifests(project_root, language):
    """Return supported dependency manifests present in a project."""
    root = Path(project_root).resolve()
    names = {
        "python": ("requirements.txt", "pyproject.toml"),
        "javascript": ("package.json",),
    }.get(language)
    if names is None:
        raise ValueError("Unsupported project language.")
    return tuple(root / name for name in names if (root / name).is_file())


def has_dependency_manifest(project_root, language):
    return bool(dependency_manifests(project_root, language))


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


def _size_bytes(root, max_bytes=MAX_DEPENDENCY_BYTES):
    """Count only regular files without following package-created symlinks."""
    root = Path(root).resolve(strict=True)
    total = 0
    pending = [root]
    while pending:
        directory = pending.pop()
        with os.scandir(directory) as entries:
            for entry in entries:
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode):
                    raise RuntimeError("Dependency output contains a symbolic link; refusing to copy it into the host.")
                if stat.S_ISDIR(info.st_mode):
                    pending.append(Path(entry.path))
                elif stat.S_ISREG(info.st_mode):
                    total += info.st_size
                    if total > max_bytes:
                        raise RuntimeError("Installed dependencies exceed the 200 MB project limit.")
                else:
                    raise RuntimeError("Dependency output contains an unsupported filesystem entry.")
    return total


def _promote_stage(stage_dir, final_dir):
    """Replace an existing dependency tree while preserving it if promotion fails."""
    stage_dir = Path(stage_dir)
    final_dir = Path(final_dir)
    backup_dir = final_dir.parent / f".{final_dir.name}.{uuid.uuid4().hex}.backup"
    had_previous = final_dir.exists() or final_dir.is_symlink()
    if final_dir.is_symlink() or (had_previous and not final_dir.is_dir()):
        raise RuntimeError("Existing dependency target is not a safe directory.")
    if had_previous:
        final_dir.rename(backup_dir)
    try:
        stage_dir.rename(final_dir)
    except Exception:
        if had_previous and backup_dir.exists():
            backup_dir.rename(final_dir)
        raise
    if had_previous:
        shutil.rmtree(backup_dir, ignore_errors=True)


def install_project_dependencies(project_id, project_path, language, data_dir, packages=(), project_root=None):
    """Build dependencies in a disposable, resource-limited container.

    Source is mounted read-only. Dependencies are built on a size-limited tmpfs
    and copied out only after a successful build. No secrets or Docker socket
    are mounted into the builder.
    """
    if not re.fullmatch(r"[a-f0-9]{12}", str(project_id)):
        raise ValueError("Invalid project identifier.")
    project_path = Path(project_path).resolve()
    data_dir = Path(data_dir).resolve()
    if not project_path.is_file() or language not in {"python", "javascript"}:
        raise ValueError("Project entry point or language is invalid.")

    safe_packages = validate_packages(language, list(packages))
    project_root = Path(project_root).resolve() if project_root is not None else project_path.parent
    if not project_root.is_dir() or project_root not in project_path.parents:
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
        auto_imports = project_root / "aadi-imports.txt"
        if not safe_packages and not requirements.is_file() and not pyproject.is_file() and not auto_imports.is_file():
            shutil.rmtree(stage_dir, ignore_errors=True)
            raise ValueError("No requirements.txt, pyproject.toml or detected-import manifest found. Add a manifest or specify packages.")
        command = [
            "python", "-m", "pip", "install", "--disable-pip-version-check",
            "--no-cache-dir", "--target", "/deps",
        ]
        if requirements.is_file():
            command += ["-r", "/src/requirements.txt"]
        elif pyproject.is_file():
            command += ["/src"]
        if auto_imports.is_file():
            command += ["-r", "/src/aadi-imports.txt"]
        command += safe_packages
    else:
        image = "node:22-alpine"
        package_json = project_root / "package.json"
        if not safe_packages and not package_json.is_file():
            shutil.rmtree(stage_dir, ignore_errors=True)
            raise ValueError("No package.json found. Add a manifest or specify packages.")
        prepare_npm = (
            "if [ -f /src/package.json ]; then cp /src/package.json /deps/package.json; "
            "else printf '{}' > /deps/package.json; fi; "
            "if [ -f /src/package-lock.json ]; then cp /src/package-lock.json /deps/package-lock.json; fi; "
            'exec npm install --prefix /deps --no-audit --no-fund "$@"'
        )
        command = ["sh", "-lc", prepare_npm, "aadi-builder", *safe_packages]

    uid, gid = 10001, 10001
    container_name = f"aadi-dep-build-{uuid.uuid4().hex[:12]}"
    try:
        inspect = _docker(["image", "inspect", image], timeout=15)
        if inspect.returncode != 0:
            pull = _docker(["pull", image], timeout=180)
            if pull.returncode != 0:
                raise RuntimeError((pull.stderr or pull.stdout)[-1200:] or "Could not download build image.")

        args = [
            "run", "-d", "--name", container_name,
            "--network", "bridge",
            "--memory", "512m", "--memory-swap", "512m",
            "--cpus", "1.0", "--pids-limit", "128",
            "--read-only", "--user", f"{uid}:{gid}",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--log-driver", "local", "--log-opt", "max-size=2m", "--log-opt", "max-file=1",
            "--tmpfs", f"/deps:rw,nosuid,size=256m,uid={uid},gid={gid},mode=0770",
            "--tmpfs", f"/home/builder:rw,nosuid,size=16m,uid={uid},gid={gid},mode=0700",
            "--tmpfs", "/tmp:rw,nosuid,size=128m",
            "-e", "HOME=/home/builder",
            "-v", f"{project_root}:/src:ro",
            image, *command,
        ]
        launched = _docker(args, timeout=45)
        if launched.returncode != 0:
            raise RuntimeError((launched.stderr or launched.stdout)[-1500:] or "Could not start dependency builder.")

        waited = _docker(["wait", container_name], timeout=600)
        logs = _docker(["logs", container_name], timeout=20)
        output = ((logs.stdout or "") + "\n" + (logs.stderr or "")).strip()
        if waited.returncode != 0:
            raise RuntimeError((waited.stderr or waited.stdout)[-1500:] or "Could not wait for dependency build.")
        try:
            exit_code = int(waited.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise RuntimeError("Dependency builder returned an invalid exit status.")
        if exit_code != 0:
            raise RuntimeError(output[-3500:] or f"Dependency installation exited with status {exit_code}.")

        copied = _docker(["cp", f"{container_name}:/deps/.", str(stage_dir)], timeout=120)
        if copied.returncode != 0:
            raise RuntimeError((copied.stderr or copied.stdout)[-1500:] or "Could not save built dependencies.")
        total = _size_bytes(stage_dir)
        if total > MAX_DEPENDENCY_BYTES:
            raise RuntimeError("Installed dependencies exceed the 200 MB project limit.")

        if language == "javascript":
            # Docker needs an existing target beneath the read-only /app bind
            # before the separate dependency mount can be attached.
            node_mountpoint = project_root / "node_modules"
            if node_mountpoint.is_symlink():
                raise RuntimeError("Project node_modules path must not be a symlink.")
            if node_mountpoint.exists() and (not node_mountpoint.is_dir() or any(node_mountpoint.iterdir())):
                raise RuntimeError("Project node_modules must be absent or empty before dependency installation.")
            node_mountpoint.mkdir(exist_ok=True)

        _promote_stage(stage_dir, final_dir)
        return f"Dependencies installed successfully ({total // (1024 * 1024)} MB).\n{output[-2500:]}"
    except subprocess.TimeoutExpired:
        raise RuntimeError("Dependency build timed out after 10 minutes.")
    finally:
        try:
            _docker(["rm", "-f", container_name], timeout=20)
        except Exception:
            pass
        if stage_dir.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)
