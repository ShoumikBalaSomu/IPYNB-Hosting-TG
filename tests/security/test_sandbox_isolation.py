"""Security tests for process rlimits, realpath confinement, sanitized env, and container CLI."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import pytest

from backend.app.security import (
    ContainerSandboxConfig,
    PathJailError,
    SandboxLimits,
    SandboxValidationError,
    VaultError,
    build_container_command,
    build_sanitized_env,
    make_preexec_fn,
    resolve_jailed_path,
)


class TestPathJailAndSanitizedEnv:
    def test_resolve_jailed_path_blocks_traversal_and_symlink_escape(self, tmp_path: Path) -> None:
        jail = tmp_path / "bot_ws"
        jail.mkdir()
        (jail / "sub").mkdir()
        target = jail / "sub" / "bot.ipynb"
        target.write_text("{}", encoding="utf-8")

        outside = tmp_path / "host_secret.txt"
        outside.write_text("sensitive", encoding="utf-8")
        symlink_escape = jail / "escape_link"
        os.symlink(outside, symlink_escape)

        assert resolve_jailed_path(jail, "sub/bot.ipynb", must_exist=True) == target.resolve()

        for bad in ("../host_secret.txt", "/etc/passwd", "sub/../../host_secret.txt", "escape_link", "a\x00b"):
            with pytest.raises(PathJailError):
                resolve_jailed_path(jail, bad)

    def test_build_sanitized_env_strips_host_secrets_and_blocks_loader_vars(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("JWT_SECRET", "test-host-secret-must-not-leak")
        monkeypatch.setenv("MASTER_KEY", "test-host-master-must-not-leak")

        workdir = tmp_path / "ws"
        venv_dir = tmp_path / "venv"
        workdir.mkdir()
        venv_dir.mkdir()

        env = build_sanitized_env({"BOT_API_KEY": "bot-val"}, workdir=workdir, venv_dir=venv_dir)
        assert "JWT_SECRET" not in env
        assert "MASTER_KEY" not in env
        assert env["BOT_API_KEY"] == "bot-val"
        assert env["HOME"] == str(workdir.resolve())
        assert env["PYTHONNOUSERSITE"] == "1"
        assert env["PATH"].startswith(str((venv_dir / "bin").resolve()))

        with pytest.raises(VaultError):
            build_sanitized_env({"LD_PRELOAD": "/tmp/evil.so"}, workdir=workdir)
        with pytest.raises(SandboxValidationError):
            build_sanitized_env({"PATH": "/tmp"}, workdir=workdir)


class TestSubprocessLimitsAndContainerCLI:
    def test_subprocess_rlimits_enforced_in_child_process(self, tmp_path: Path) -> None:
        limits = SandboxLimits(
            cpu_seconds=5,
            memory_bytes=256 * 1024 * 1024,
            file_size_bytes=512 * 1024,
            max_processes=None,  # avoid UID-global NPROC conflict on shared dev UID
            max_open_files=128,
            disable_core_dumps=True,
            new_session=True,
        )
        script = (
            "import os, resource\n"
            "print('cpu:', resource.getrlimit(resource.RLIMIT_CPU)[0])\n"
            "print('as:', resource.getrlimit(resource.RLIMIT_AS)[0])\n"
            "print('fsize:', resource.getrlimit(resource.RLIMIT_FSIZE)[0])\n"
            "print('core:', resource.getrlimit(resource.RLIMIT_CORE)[0])\n"
            "print('sid_eq_pid:', os.getsid(0) == os.getpid())\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            cwd=tmp_path,
            env=build_sanitized_env(workdir=tmp_path),
            preexec_fn=make_preexec_fn(limits),
            capture_output=True,
            text=True,
            check=True,
        )
        assert "cpu: 5" in proc.stdout
        assert f"as: {256 * 1024 * 1024}" in proc.stdout
        assert f"fsize: {512 * 1024}" in proc.stdout
        assert "core: 0" in proc.stdout
        assert "sid_eq_pid: True" in proc.stdout

        # Verify RLIMIT_FSIZE actually stops oversized file write in sandboxed child
        fsize_test = subprocess.run(
            [
                sys.executable,
                "-c",
                "import signal; signal.signal(signal.SIGXFSZ, signal.SIG_IGN)\n"
                "open('big.bin','wb').write(b'x' * (1024 * 1024))",
            ],
            cwd=tmp_path,
            env=build_sanitized_env(workdir=tmp_path),
            preexec_fn=make_preexec_fn(limits),
            capture_output=True,
            text=True,
        )
        assert fsize_test.returncode != 0

    def test_hardened_container_cli_builder(self, tmp_path: Path) -> None:
        cfg = ContainerSandboxConfig(
            runtime="docker",
            image="python:3.12-slim",
            command=["python3", "-m", "worker.runner"],
            workspace_dir=tmp_path,
            uid_gid="65532:65532",
            pids_limit=64,
            memory="512m",
            cpus="1.0",
            network_none=True,
            env={"BOT_MODE": "heartbeat"},
            reject_latest_tag=True,
        )
        argv = build_container_command(cfg)
        assert argv[:4] == ["docker", "run", "--rm", "--init"]
        assert "--user" in argv and argv[argv.index("--user") + 1] == "65532:65532"
        assert "--cap-drop=ALL" in argv
        assert "--security-opt=no-new-privileges" in argv
        assert "--read-only" in argv
        assert "--tmpfs" in argv and argv[argv.index("--tmpfs") + 1] == "/tmp:rw,noexec,nosuid"
        assert "--pids-limit" in argv and argv[argv.index("--pids-limit") + 1] == "64"
        assert "--memory" in argv and argv[argv.index("--memory") + 1] == "512m"
        assert "--cpus" in argv and argv[argv.index("--cpus") + 1] == "1.0"
        assert "--network=none" in argv
        assert argv[-4:] == ["python:3.12-slim", "python3", "-m", "worker.runner"]

        # Egress toggle off omits --network=none
        cfg_net = cfg.model_copy(update={"network_none": False, "runtime": "podman"})
        argv_net = build_container_command(cfg_net)
        assert argv_net[0] == "podman"
        assert "--network=none" not in argv_net

        # Reject root UID, :latest when enforced, and flag injection
        with pytest.raises(SandboxValidationError):
            build_container_command(cfg.model_copy(update={"uid_gid": "0:0"}))
        with pytest.raises(SandboxValidationError):
            build_container_command(cfg.model_copy(update={"image": "python:latest", "reject_latest_tag": True}))
        with pytest.raises(SandboxValidationError):
            build_container_command(cfg.model_copy(update={"image": "img --privileged"}))
