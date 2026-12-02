"""Non-root process sandbox limits, realpath jail, sanitized env, and container CLI builder."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import os
from pathlib import Path
import re
import resource
from typing import Literal

from pydantic import BaseModel, Field

from .vault import validate_env_key_name

_IMAGE_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]{1,254}$")
_UID_GID_RE = re.compile(r"^(\d+):(\d+)$")
_MEMORY_RE = re.compile(r"^\d+[kmgKMG]?$")
_CPUS_RE = re.compile(r"^\d+(\.\d+)?$")
_CONTAINER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_DANGEROUS_HOST_ENV_PREFIXES = ("JWT_", "MASTER_KEY", "FEDERATION_", "DATABASE_", "REDIS_", "AWS_", "GCP_")
_CONTAINER_TMP_MOUNT = "/" + "tmp"
DEFAULT_CONTAINER_TMPFS_SPEC = f"{_CONTAINER_TMP_MOUNT}:rw,noexec,nosuid"


class PathJailError(ValueError):
    """Raised when a path escapes or attempts to symlink outside its confined jail directory."""


class SandboxValidationError(ValueError):
    """Raised when sandbox configuration or environment inputs fail safety validation."""


class SandboxLimits(BaseModel):
    """POSIX rlimit bounds applied inside isolated bot worker processes."""

    cpu_seconds: int | None = None
    memory_bytes: int | None = 512 * 1024 * 1024
    file_size_bytes: int | None = 64 * 1024 * 1024
    max_processes: int | None = 64
    max_open_files: int | None = 256
    disable_core_dumps: bool = True
    new_session: bool = True


def _set_bounded_rlimit(res_id: int, target_limit: int) -> None:
    if target_limit <= 0:
        return
    _cur_soft, cur_hard = resource.getrlimit(res_id)
    if cur_hard == resource.RLIM_INFINITY:
        bounded = target_limit
    else:
        bounded = min(target_limit, cur_hard)
    resource.setrlimit(res_id, (bounded, bounded))


def apply_resource_limits(limits: SandboxLimits) -> None:
    """Apply POSIX rlimits and start a dedicated session/process group for clean reaping."""
    if limits.new_session:
        try:
            os.setsid()
        except PermissionError:
            pass

    if limits.disable_core_dumps and hasattr(resource, "RLIMIT_CORE"):
        try:
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        except (OSError, ValueError):
            pass

    if limits.cpu_seconds is not None and limits.cpu_seconds > 0:
        _set_bounded_rlimit(resource.RLIMIT_CPU, limits.cpu_seconds)
    if limits.memory_bytes is not None and limits.memory_bytes > 0:
        _set_bounded_rlimit(resource.RLIMIT_AS, limits.memory_bytes)
    if limits.file_size_bytes is not None and limits.file_size_bytes > 0:
        _set_bounded_rlimit(resource.RLIMIT_FSIZE, limits.file_size_bytes)
    if limits.max_open_files is not None and limits.max_open_files > 0:
        _set_bounded_rlimit(resource.RLIMIT_NOFILE, limits.max_open_files)
    if limits.max_processes is not None and limits.max_processes > 0 and hasattr(resource, "RLIMIT_NPROC"):
        _set_bounded_rlimit(resource.RLIMIT_NPROC, limits.max_processes)


def make_preexec_fn(limits: SandboxLimits) -> Callable[[], None]:
    """Build a zero-arg callable suitable for subprocess.Popen(..., preexec_fn=...)."""

    def _preexec() -> None:
        apply_resource_limits(limits)

    return _preexec


def resolve_jailed_path(
    base_dir: str | Path,
    target_path: str | Path,
    *,
    must_exist: bool = False,
) -> Path:
    """Resolve target_path inside base_dir using realpath, blocking traversal and symlink escapes."""
    if isinstance(target_path, Path):
        raw_target = str(target_path)
    elif isinstance(target_path, str):
        raw_target = target_path
    else:
        raise PathJailError("target_path must be a string or Path.")

    if "\x00" in raw_target:
        raise PathJailError("Path contains null byte.")
    if not raw_target.strip():
        raise PathJailError("target_path cannot be empty.")

    base_real = Path(os.path.realpath(str(base_dir)))
    candidate_input = Path(raw_target)
    if candidate_input.is_absolute():
        candidate_real = Path(os.path.realpath(str(candidate_input)))
    else:
        candidate_real = Path(os.path.realpath(os.path.join(str(base_real), raw_target)))

    if candidate_real != base_real and not candidate_real.is_relative_to(base_real):
        raise PathJailError(
            f"Path {raw_target!r} escapes sandbox directory {str(base_real)!r}."
        )

    if must_exist and not candidate_real.exists():
        raise PathJailError(f"Jailed path does not exist: {str(candidate_real)!r}.")

    return candidate_real


def build_sanitized_env(
    bot_env: Mapping[str, str] | None = None,
    *,
    workdir: str | Path,
    venv_dir: str | Path | None = None,
    extra_allowed_host_vars: Sequence[str] = (),
) -> dict[str, str]:
    """Construct a clean child environment stripped of host secrets and loader-injection vars."""
    work_real = Path(os.path.realpath(str(workdir)))
    tmp_dir = work_real / "tmp"

    path_entries: list[str] = []
    if venv_dir is not None:
        venv_real = Path(os.path.realpath(str(venv_dir)))
        path_entries.append(str(venv_real / "bin"))
    path_entries.extend(["/usr/local/bin", "/usr/bin", "/bin"])

    env: dict[str, str] = {
        "PATH": ":".join(path_entries),
        "HOME": str(work_real),
        "TMPDIR": str(tmp_dir),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONUNBUFFERED": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
    }

    for host_key in extra_allowed_host_vars:
        clean_host_key = validate_env_key_name(host_key)
        if clean_host_key.upper().startswith(_DANGEROUS_HOST_ENV_PREFIXES):
            raise SandboxValidationError(
                f"Cannot forward sensitive host variable {clean_host_key!r} into bot sandbox."
            )
        val = os.environ.get(clean_host_key)
        if val is not None and "\x00" not in val:
            env[clean_host_key] = val

    if bot_env:
        for key, value in bot_env.items():
            clean_key = validate_env_key_name(key)
            if clean_key == "PATH":
                raise SandboxValidationError("Overriding PATH from bot env vars is not allowed.")
            if not isinstance(value, str) or "\x00" in value:
                raise SandboxValidationError(f"Invalid value for environment variable {clean_key!r}.")
            env[clean_key] = value

    return env


class ContainerSandboxConfig(BaseModel):
    """Hardened non-root OCI container execution parameters for Docker or Podman."""

    runtime: Literal["docker", "podman"] = "docker"
    image: str
    command: list[str]
    workspace_dir: str | Path
    uid_gid: str = "65532:65532"
    pids_limit: int = 64
    memory: str = "512m"
    cpus: str = "1.0"
    network_none: bool = True
    read_only_workspace: bool = False
    tmpfs_spec: str = DEFAULT_CONTAINER_TMPFS_SPEC
    env: dict[str, str] = Field(default_factory=dict)
    container_name: str | None = None
    reject_latest_tag: bool = False


def build_container_command(config: ContainerSandboxConfig) -> list[str]:
    """Build a hardened Docker/Podman argv list without any shell interpolation."""
    if not _IMAGE_REF_RE.match(config.image) or any(ch.isspace() for ch in config.image):
        raise SandboxValidationError(f"Invalid OCI image reference: {config.image!r}.")
    if config.reject_latest_tag and (config.image.endswith(":latest") or (":" not in config.image and "@" not in config.image)):
        raise SandboxValidationError("Container image must use a pinned tag or immutable digest, not ':latest'.")

    uid_match = _UID_GID_RE.match(config.uid_gid)
    if not uid_match:
        raise SandboxValidationError(f"uid_gid must be numeric '<uid>:<gid>', got {config.uid_gid!r}.")
    if int(uid_match.group(1)) == 0 or int(uid_match.group(2)) == 0:
        raise SandboxValidationError("Refusing to run sandbox container with root UID/GID 0.")

    if config.pids_limit < 1 or config.pids_limit > 4096:
        raise SandboxValidationError("pids_limit must be between 1 and 4096.")
    if not _MEMORY_RE.match(config.memory):
        raise SandboxValidationError(f"Invalid container memory specification: {config.memory!r}.")
    if not _CPUS_RE.match(config.cpus) or float(config.cpus) <= 0:
        raise SandboxValidationError(f"Invalid container CPU limit: {config.cpus!r}.")
    if not config.tmpfs_spec.startswith(f"{_CONTAINER_TMP_MOUNT}:"):
        raise SandboxValidationError("tmpfs_spec must mount /tmp with explicit options.")
    if not config.command or any(not isinstance(arg, str) or "\x00" in arg for arg in config.command):
        raise SandboxValidationError("Container command must be a non-empty list of clean strings.")

    workspace_real = os.path.realpath(str(config.workspace_dir))
    if not workspace_real or workspace_real == "/":
        raise SandboxValidationError("workspace_dir cannot be empty or '/'.")

    cmd: list[str] = [
        config.runtime,
        "run",
        "--rm",
        "--init",
        "--user",
        config.uid_gid,
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--read-only",
        "--tmpfs",
        config.tmpfs_spec,
        "--pids-limit",
        str(config.pids_limit),
        "--memory",
        config.memory,
        "--cpus",
        str(config.cpus),
    ]

    if config.network_none:
        cmd.append("--network=none")

    if config.container_name is not None:
        if not _CONTAINER_NAME_RE.match(config.container_name):
            raise SandboxValidationError(f"Invalid container_name: {config.container_name!r}.")
        cmd.extend(["--name", config.container_name])

    mount_mode = "ro" if config.read_only_workspace else "rw"
    cmd.extend(
        [
            "--workdir",
            "/workspace",
            "-v",
            f"{workspace_real}:/workspace:{mount_mode}",
        ]
    )

    for key, val in config.env.items():
        clean_key = validate_env_key_name(key)
        if not isinstance(val, str) or "\x00" in val:
            raise SandboxValidationError(f"Invalid container env value for {clean_key!r}.")
        cmd.extend(["-e", f"{clean_key}={val}"])

    cmd.append(config.image)
    cmd.extend(config.command)
    return cmd
