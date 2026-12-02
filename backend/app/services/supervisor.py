"""Long-running bot process supervisor with isolated venvs, exponential backoff, and zero-zombie reaping."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import signal
import sys
import tempfile
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ..config import Settings
from ..models import Bot, BotEnvVar, BotLog, NodeJob, NotebookVersion, WorkerNode
from ..security import (
    ContainerSandboxConfig,
    SandboxLimits,
    SecretVault,
    build_container_command,
    build_sanitized_env,
    resolve_jailed_path,
)
from .errors import explain_error_text
from .events import EventBus
from .telemetry import TelemetryService
from .uptime import open_incident, record_uptime_check, resolve_open_incidents, select_healthy_node
from .webhooks import WebhookDispatcher

# Ensure `worker` package at repo root is importable when uvicorn runs from `backend/`
_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from worker.notebook_engine import (  # noqa: E402
    build_execution_plan,
    ensure_bot_venv,
    extract_notebook_cells,
)

logger = logging.getLogger(__name__)
RUNNER_PATH = _REPO_ROOT / "worker" / "runner.py"


@dataclass
class ManagedProcess:
    bot_id: str
    run_id: str
    process: asyncio.subprocess.Process
    pgid: int
    plan_path: Path
    stop_requested: bool = False
    recent_stderr: deque[str] = field(default_factory=lambda: deque(maxlen=25))
    stdout_task: asyncio.Task[None] | None = None
    stderr_task: asyncio.Task[None] | None = None
    watch_task: asyncio.Task[None] | None = None


class BotSupervisor:
    """Supervises local bot processes and dispatches remote federated node jobs."""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        event_bus: EventBus,
        vault: SecretVault,
        telemetry: TelemetryService,
        webhook_dispatcher: WebhookDispatcher,
        local_node_id: str,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._event_bus = event_bus
        self._vault = vault
        self._telemetry = telemetry
        self._webhook_dispatcher = webhook_dispatcher
        self.local_node_id = local_node_id

        self._processes: dict[str, ManagedProcess] = {}
        self._restart_tasks: dict[str, asyncio.Task[None]] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._background_tasks: set[asyncio.Task[None]] = set()

    def update_vault(self, vault: SecretVault) -> None:
        self._vault = vault

    def _get_lock(self, bot_id: str) -> asyncio.Lock:
        lock = self._locks.get(bot_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[bot_id] = lock
        return lock

    async def _append_log(
        self,
        session: AsyncSession,
        *,
        bot_id: str,
        run_id: str | None,
        stream: str,
        level: str,
        message: str,
        cell_index: int | None = None,
    ) -> None:
        row = BotLog(
            bot_id=bot_id,
            run_id=run_id,
            stream=stream,
            level=level,
            cell_index=cell_index,
            message=message,
            created_at=datetime.now(timezone.utc),
        )
        session.add(row)
        await session.commit()
        await self._event_bus.publish(
            f"bot_logs:{bot_id}",
            "log.line",
            {
                "id": row.id,
                "bot_id": bot_id,
                "run_id": run_id,
                "stream": stream,
                "level": level,
                "cell_index": cell_index,
                "message": message,
                "created_at": row.created_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            },
        )

    async def _emit_bot_status(self, bot: Bot, extra: dict[str, Any] | None = None) -> None:
        payload = {
            "bot_id": bot.id,
            "name": bot.name,
            "status": bot.status,
            "desired_state": bot.desired_state,
            "pid": bot.pid,
            "restart_count": bot.restart_count,
            "last_exit_code": bot.last_exit_code,
            "assigned_node_id": bot.assigned_node_id,
        }
        if extra:
            payload.update(extra)
        await self._event_bus.publish("global:status", "bot.status", payload)

    async def schedule_start(self, bot_id: str, **kwargs: Any) -> None:
        """Fire-and-forget start task (used by failover and scheduled runs)."""
        task = asyncio.create_task(self.start_bot(bot_id, **kwargs))
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    def _cancel_restart_timer(self, bot_id: str) -> None:
        task = self._restart_tasks.pop(bot_id, None)
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()

    async def start_bot(
        self,
        bot_id: str,
        *,
        run_mode: str = "full",
        start_cell: int | None = None,
        end_cell: int | None = None,
        node_id: str | None = None,
        reset_restarts: bool = True,
    ) -> Bot:
        """Start (or run cell range of) a bot on the assigned local or federated worker node."""
        lock = self._get_lock(bot_id)
        async with lock:
            self._cancel_restart_timer(bot_id)
            if bot_id in self._processes:
                await self._stop_local_locked(bot_id, force=False)

            async with self._session_factory() as session:
                bot = await session.get(Bot, bot_id)
                if bot is None:
                    raise ValueError(f"Bot {bot_id!r} not found.")
                if not bot.active_version_id:
                    raise ValueError("Bot has no uploaded notebook version yet.")

                version = await session.get(NotebookVersion, bot.active_version_id)
                if version is None:
                    raise ValueError("Active notebook version missing.")

                # Determine execution node
                target_node_id = node_id or bot.assigned_node_id or bot.preferred_node_id
                target_node = await session.get(WorkerNode, target_node_id) if target_node_id else None
                if target_node is None or target_node.status != "Online":
                    target_node = await select_healthy_node(
                        session, preferred_node_id=bot.preferred_node_id
                    )
                if target_node is None:
                    target_node = await session.get(WorkerNode, self.local_node_id)

                bot.assigned_node_id = target_node.id if target_node else self.local_node_id
                bot.run_mode = run_mode
                bot.start_cell = start_cell if run_mode == "cell_range" else None
                bot.end_cell = end_cell if run_mode == "cell_range" else None
                bot.desired_state = "running"
                bot.status = "Starting"
                bot.last_error = None
                bot.last_error_explanation = None
                if reset_restarts:
                    bot.restart_count = 0
                await session.commit()
                await self._emit_bot_status(bot)

                # Remote federated node execution via NodeJob queue
                if bot.assigned_node_id != self.local_node_id:
                    job = NodeJob(
                        bot_id=bot.id,
                        node_id=bot.assigned_node_id,
                        version_id=version.id,
                        action="run_cells" if run_mode == "cell_range" else "start",
                        start_cell=bot.start_cell,
                        end_cell=bot.end_cell,
                        status="pending",
                        payload={"run_mode": run_mode},
                    )
                    session.add(job)
                    await session.commit()
                    await self._append_log(
                        session,
                        bot_id=bot.id,
                        run_id=job.id,
                        stream="system",
                        level="INFO",
                        message=f"Queued {job.action} job {job.id} for federated node {target_node.name if target_node else bot.assigned_node_id}.",
                    )
                    await session.refresh(bot)
                    return bot

                # Local execution path
                run_id = str(uuid.uuid4())
                try:
                    nb_dict = json.loads(version.raw_ipynb_json)
                    extracted = extract_notebook_cells(
                        nb_dict,
                        start_cell=bot.start_cell,
                        end_cell=bot.end_cell,
                    )
                except Exception as exc:
                    bot.status = "Crashed"
                    bot.desired_state = "stopped"
                    bot.last_error = str(exc)
                    bot.last_error_explanation = explain_error_text(str(exc), exit_code=1)
                    await session.commit()
                    await self._emit_bot_status(bot)
                    raise

                for warn in extracted.rejected_magics:
                    await self._append_log(
                        session,
                        bot_id=bot.id,
                        run_id=run_id,
                        stream="system",
                        level="WARN",
                        message=warn,
                    )

                bot_ws = resolve_jailed_path(self._settings.workspaces_dir, bot.id)
                bot_ws.mkdir(parents=True, exist_ok=True)
                (bot_ws / "tmp").mkdir(parents=True, exist_ok=True)
                req_file = bot_ws / "requirements.txt"
                req_text = req_file.read_text(encoding="utf-8") if req_file.is_file() else None

                bot.venv_status = "installing"
                await session.commit()

                install_logs: list[str] = []
                try:
                    venv_python = await asyncio.to_thread(
                        ensure_bot_venv,
                        bot_ws,
                        packages=extracted.pip_packages,
                        requirements_text=req_text,
                        pip_cache_dir=self._settings.workspaces_dir / ".pip-cache",
                        on_log=install_logs.append,
                    )
                    bot.venv_status = "ready"
                    bot.venv_log = "\n".join(install_logs[-50:]) if install_logs else "Ready (cached)"
                except Exception as exc:
                    bot.venv_status = "error"
                    bot.venv_log = str(exc)
                    bot.status = "Crashed"
                    bot.desired_state = "stopped"
                    bot.last_error = str(exc)
                    bot.last_error_explanation = explain_error_text(str(exc))
                    await session.commit()
                    await self._append_log(
                        session,
                        bot_id=bot.id,
                        run_id=run_id,
                        stream="stderr",
                        level="ERROR",
                        message=f"Virtualenv setup failed: {exc}",
                    )
                    await self._emit_bot_status(bot)
                    raise

                for line in install_logs:
                    await self._append_log(
                        session,
                        bot_id=bot.id,
                        run_id=run_id,
                        stream="system",
                        level="INFO",
                        message=line,
                    )

                # Decrypt per-bot env vars only in-memory for child process
                env_res = await session.execute(
                    select(BotEnvVar).where(BotEnvVar.bot_id == bot.id)
                )
                decrypted_env: dict[str, str] = {}
                for ev in env_res.scalars().all():
                    decrypted_env[ev.key] = self._vault.decrypt(bot.id, ev.key, ev.encrypted_value)
                decrypted_env.setdefault("BOT_ID", bot.name)
                decrypted_env["BOT_ACCESS_MODE"] = bot.access_mode or "everyone"
                decrypted_env["BOT_ALLOWED_USERS"] = ",".join(bot.allowed_users or [])
                decrypted_env["BOT_BLOCKED_USERS"] = ",".join(bot.blocked_users or [])
                decrypted_env["BOT_ACCESS_DENIED_MESSAGE"] = (
                    bot.access_denied_message or "You do not have permission to use this bot."
                )

                sanitized_env = build_sanitized_env(
                    decrypted_env,
                    workdir=bot_ws,
                    venv_dir=bot_ws / "venv",
                )
                decrypted_env.clear()

                limits = SandboxLimits(
                    cpu_seconds=self._settings.sandbox_max_cpu_seconds or None,
                    memory_bytes=max(bot.ram_limit_mb, 64) * 1024 * 1024,
                    file_size_bytes=self._settings.sandbox_max_file_size_mb * 1024 * 1024,
                    max_processes=self._settings.sandbox_max_pids,
                    new_session=True,
                )
                plan_data = build_execution_plan(
                    bot_id=bot.id,
                    cells=extracted.cells,
                    limits=limits.model_dump(),
                )
                fd, plan_path_str = tempfile.mkstemp(
                    prefix=f"plan_{bot.id}_", suffix=".json", dir=str(bot_ws / "tmp")
                )
                os.close(fd)
                plan_path = Path(plan_path_str)
                plan_path.write_text(json.dumps(plan_data), encoding="utf-8")

                if self._settings.sandbox_mode in {"docker", "podman"}:
                    cmd = build_container_command(
                        ContainerSandboxConfig(
                            runtime=self._settings.sandbox_mode,
                            image=self._settings.sandbox_image,
                            command=[
                                "python3",
                                "-u",
                                "/app/worker/runner.py",
                                "--plan",
                                f"/workspace/tmp/{plan_path.name}",
                            ],
                            workspace_dir=bot_ws,
                            pids_limit=self._settings.sandbox_max_pids,
                            memory=f"{max(bot.ram_limit_mb, 64)}m",
                            cpus=str(max(bot.cpu_limit_percent / 100.0, 0.25)),
                            network_none=self._settings.sandbox_network_none,
                            env=sanitized_env,
                        )
                    )
                else:
                    cmd = [str(venv_python), "-u", str(RUNNER_PATH), "--plan", str(plan_path)]

                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    cwd=str(bot_ws),
                    env=sanitized_env,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    start_new_session=True,
                )
                try:
                    pgid = os.getpgid(proc.pid)
                except OSError:
                    pgid = proc.pid

                managed = ManagedProcess(
                    bot_id=bot.id,
                    run_id=run_id,
                    process=proc,
                    pgid=pgid,
                    plan_path=plan_path,
                )
                self._processes[bot.id] = managed

                now = datetime.now(timezone.utc)
                bot.pid = proc.pid
                bot.status = "Online"
                bot.last_started_at = now
                bot.last_heartbeat_at = now
                bot.last_exit_code = None
                await resolve_open_incidents(session, "bot", bot.id)
                await record_uptime_check(session, "bot", bot.id, "Online", True, latency_ms=1.0)
                await session.commit()

                await self._append_log(
                    session,
                    bot_id=bot.id,
                    run_id=run_id,
                    stream="system",
                    level="INFO",
                    message=(
                        f"Started bot '{bot.name}' (pid={proc.pid}, mode={run_mode}"
                        + (
                            f", cells={bot.start_cell}..{bot.end_cell}"
                            if run_mode == "cell_range"
                            else ""
                        )
                        + ")."
                    ),
                )
                await self._emit_bot_status(bot)
                await self._webhook_dispatcher.dispatch(
                    session,
                    "bot.online",
                    {
                        "title": f"Bot '{bot.name}' is Online",
                        "detail": f"Started pid={proc.pid} on local node.",
                        "bot_id": bot.id,
                    },
                )
                await session.commit()

                managed.stdout_task = asyncio.create_task(
                    self._read_stream(managed, proc.stdout, "stdout")
                )
                managed.stderr_task = asyncio.create_task(
                    self._read_stream(managed, proc.stderr, "stderr")
                )
                managed.watch_task = asyncio.create_task(self._watch_process(managed))

                await session.refresh(bot)
                return bot

    async def _read_stream(
        self,
        managed: ManagedProcess,
        stream: asyncio.StreamReader | None,
        stream_name: str,
    ) -> None:
        if stream is None:
            return
        while True:
            raw_line = await stream.readline()
            if not raw_line:
                break
            line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
            if stream_name == "stderr":
                managed.recent_stderr.append(line)
            async with self._session_factory() as session:
                await self._append_log(
                    session,
                    bot_id=managed.bot_id,
                    run_id=managed.run_id,
                    stream=stream_name,
                    level="ERROR" if stream_name == "stderr" else "INFO",
                    message=line,
                )

    async def _watch_process(self, managed: ManagedProcess) -> None:
        rc = await managed.process.wait()
        for task in (managed.stdout_task, managed.stderr_task):
            if task is not None:
                with contextlib.suppress(Exception):
                    await task

        try:
            managed.plan_path.unlink(missing_ok=True)
        except OSError:
            pass

        self._telemetry.forget_process(managed.bot_id, managed.process.pid)
        current = self._processes.get(managed.bot_id)
        if current is managed:
            self._processes.pop(managed.bot_id, None)

        if managed.stop_requested:
            return

        now = datetime.now(timezone.utc)
        stderr_tail = "\n".join(managed.recent_stderr).strip()

        async with self._session_factory() as session:
            bot = await session.get(Bot, managed.bot_id)
            if bot is None:
                return

            bot.pid = None
            bot.cpu_percent = 0.0
            bot.ram_mb = 0.0
            bot.last_exit_code = rc
            bot.last_stopped_at = now

            should_restart = False
            if bot.desired_state == "running":
                if rc == 0 and bot.restart_policy == "always" and bot.run_mode == "full":
                    should_restart = bot.restart_count < bot.max_restarts
                elif rc != 0 and bot.restart_policy in {"always", "on-failure"}:
                    should_restart = bot.restart_count < bot.max_restarts

            if rc == 0 and not should_restart:
                bot.status = "Stopped"
                bot.desired_state = "stopped"
                await session.commit()
                await self._append_log(
                    session,
                    bot_id=bot.id,
                    run_id=managed.run_id,
                    stream="system",
                    level="INFO",
                    message=f"Bot '{bot.name}' exited cleanly (exit code 0).",
                )
                await self._emit_bot_status(bot)
                return

            detail = stderr_tail or f"Process exited with code {rc}"
            explanation = explain_error_text(detail, exit_code=rc)
            bot.last_error = detail[:4000]
            bot.last_error_explanation = explanation

            if should_restart:
                bot.restart_count += 1
                delay = min(
                    bot.backoff_base_seconds * (2 ** (bot.restart_count - 1)),
                    bot.backoff_max_seconds,
                )
                bot.status = "Degraded/Restarting"
                await record_uptime_check(session, "bot", bot.id, "Degraded/Restarting", False)
                inc, _created = await open_incident(
                    session=session,
                    target_type="bot",
                    target_id=bot.id,
                    target_name=bot.name,
                    severity="warning",
                    title=f"Bot '{bot.name}' crashed (restarting #{bot.restart_count})",
                    detail=detail[:2000],
                    explanation=explanation,
                    exit_code=rc,
                )
                await session.commit()
                await self._append_log(
                    session,
                    bot_id=bot.id,
                    run_id=managed.run_id,
                    stream="system",
                    level="WARN",
                    message=(
                        f"Bot '{bot.name}' exited with code {rc}; restarting in {delay:.2f}s "
                        f"(attempt {bot.restart_count}/{bot.max_restarts})."
                    ),
                )
                await self._emit_bot_status(bot, {"incident_id": inc.id, "retry_in_seconds": delay})
                await self._webhook_dispatcher.dispatch(
                    session,
                    "bot.restarted",
                    {
                        "title": f"Bot '{bot.name}' auto-restarting (#{bot.restart_count})",
                        "detail": detail[:500],
                        "exit_code": rc,
                        "bot_id": bot.id,
                    },
                )
                await session.commit()

                self._restart_tasks[bot.id] = asyncio.create_task(
                    self._delayed_restart(
                        bot.id,
                        delay=delay,
                        run_mode=bot.run_mode,
                        start_cell=bot.start_cell,
                        end_cell=bot.end_cell,
                    )
                )
            else:
                bot.status = "Crashed"
                bot.desired_state = "stopped"
                await record_uptime_check(session, "bot", bot.id, "Crashed", False)
                inc, _created = await open_incident(
                    session=session,
                    target_type="bot",
                    target_id=bot.id,
                    target_name=bot.name,
                    severity="critical",
                    title=f"Bot '{bot.name}' crashed (exit code {rc})",
                    detail=detail[:2000],
                    explanation=explanation,
                    exit_code=rc,
                )
                await session.commit()
                await self._append_log(
                    session,
                    bot_id=bot.id,
                    run_id=managed.run_id,
                    stream="system",
                    level="ERROR",
                    message=f"Bot '{bot.name}' crashed with exit code {rc}: {explanation}",
                )
                await self._emit_bot_status(bot, {"incident_id": inc.id})
                await self._webhook_dispatcher.dispatch(
                    session,
                    "bot.crashed",
                    {
                        "title": f"Bot '{bot.name}' crashed (exit {rc})",
                        "detail": explanation,
                        "exit_code": rc,
                        "bot_id": bot.id,
                    },
                )
                await session.commit()

    async def _delayed_restart(
        self,
        bot_id: str,
        *,
        delay: float,
        run_mode: str,
        start_cell: int | None,
        end_cell: int | None,
    ) -> None:
        try:
            await asyncio.sleep(delay)
            await self.start_bot(
                bot_id,
                run_mode=run_mode,
                start_cell=start_cell,
                end_cell=end_cell,
                reset_restarts=False,
            )
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.error("Delayed restart failed for bot %s: %s", bot_id, exc)

    async def _stop_local_locked(self, bot_id: str, *, force: bool = False, timeout: float = 5.0) -> int | None:
        managed = self._processes.pop(bot_id, None)
        if managed is None:
            return None
        managed.stop_requested = True
        proc = managed.process
        rc: int | None = proc.returncode
        if rc is None:
            sig = signal.SIGKILL if force else signal.SIGTERM
            try:
                os.killpg(managed.pgid, sig)
            except ProcessLookupError:
                pass
            try:
                rc = await asyncio.wait_for(proc.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                try:
                    os.killpg(managed.pgid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                rc = await proc.wait()

        for task in (managed.stdout_task, managed.stderr_task, managed.watch_task):
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass

        try:
            managed.plan_path.unlink(missing_ok=True)
        except OSError:
            pass
        self._telemetry.forget_process(bot_id, proc.pid)
        return rc

    async def stop_bot(self, bot_id: str, *, force: bool = False, timeout: float = 5.0) -> Bot:
        """Stop or force-kill a bot process cleanly with zero orphan/zombie processes."""
        lock = self._get_lock(bot_id)
        async with lock:
            self._cancel_restart_timer(bot_id)
            rc = await self._stop_local_locked(bot_id, force=force, timeout=timeout)

            async with self._session_factory() as session:
                bot = await session.get(Bot, bot_id)
                if bot is None:
                    raise ValueError(f"Bot {bot_id!r} not found.")

                if bot.assigned_node_id and bot.assigned_node_id != self.local_node_id:
                    session.add(
                        NodeJob(
                            bot_id=bot.id,
                            node_id=bot.assigned_node_id,
                            version_id=bot.active_version_id,
                            action="kill" if force else "stop",
                            status="pending",
                            payload={},
                        )
                    )

                now = datetime.now(timezone.utc)
                bot.desired_state = "stopped"
                bot.status = "Stopped"
                bot.pid = None
                bot.cpu_percent = 0.0
                bot.ram_mb = 0.0
                bot.last_stopped_at = now
                if rc is not None:
                    bot.last_exit_code = rc
                await session.commit()
                await self._append_log(
                    session,
                    bot_id=bot.id,
                    run_id=None,
                    stream="system",
                    level="INFO",
                    message=(
                        f"{'Force-killed (SIGKILL)' if force else 'Stopped (SIGTERM)'} bot '{bot.name}'."
                    ),
                )
                await self._emit_bot_status(bot)
                await session.refresh(bot)
                return bot

    async def restart_bot(self, bot_id: str) -> Bot:
        """Gracefully stop and restart a bot using its configured run_mode/cells."""
        async with self._session_factory() as session:
            bot = await session.get(Bot, bot_id)
            if bot is None:
                raise ValueError(f"Bot {bot_id!r} not found.")
            run_mode = bot.run_mode
            start_cell = bot.start_cell
            end_cell = bot.end_cell
        await self.stop_bot(bot_id, force=False)
        return await self.start_bot(
            bot_id,
            run_mode=run_mode,
            start_cell=start_cell,
            end_cell=end_cell,
            reset_restarts=True,
        )

    async def shutdown_all(self) -> None:
        """Stop all active local bots and background tasks during server shutdown."""
        for bot_id in list(self._restart_tasks.keys()):
            self._cancel_restart_timer(bot_id)
        for bot_id in list(self._processes.keys()):
            try:
                await self.stop_bot(bot_id, force=False, timeout=3.0)
            except Exception as exc:
                logger.warning("Error stopping bot %s on shutdown: %s", bot_id, exc)
        for task in list(self._background_tasks):
            if not task.done():
                task.cancel()
