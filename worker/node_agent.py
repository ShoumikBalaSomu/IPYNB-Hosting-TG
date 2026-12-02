#!/usr/bin/env python3
"""
Federated Worker Node Agent for IPYNB Hosting Server.

Registers with the control plane, exposes an HTTP `/health` endpoint (for Render, Koyeb,
Google Cloud Run, Azure Container Apps, Docker healthchecks), sends periodic `psutil`
metrics + heartbeats, polls assigned jobs, runs sandboxed `.ipynb` bots in isolated
virtualenvs, streams stdout/stderr logs, and reaps process groups cleanly on stop/kill.
"""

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
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import psutil

try:
    from backend.app.security.sandbox import (
        SandboxLimits,
        build_sanitized_env,
        resolve_jailed_path,
    )
except ImportError:  # Standalone worker container without backend mounted
    from pydantic import BaseModel

    class SandboxLimits(BaseModel):  # type: ignore[no-redef]
        cpu_seconds: int | None = None
        memory_bytes: int | None = 512 * 1024 * 1024
        file_size_bytes: int | None = 64 * 1024 * 1024
        max_processes: int | None = 64
        max_open_files: int | None = 256
        disable_core_dumps: bool = True
        new_session: bool = True

    def resolve_jailed_path(base_dir: str | Path, target_path: str | Path, *, must_exist: bool = False) -> Path:  # type: ignore[misc]
        base_real = Path(os.path.realpath(str(base_dir)))
        cand = Path(os.path.realpath(os.path.join(str(base_real), str(target_path))))
        if cand != base_real and not cand.is_relative_to(base_real):
            raise ValueError(f"Path {target_path!r} escapes {base_real}")
        return cand

    def build_sanitized_env(  # type: ignore[misc]
        bot_env: dict[str, str] | None = None,
        *,
        workdir: str | Path,
        venv_dir: str | Path | None = None,
    ) -> dict[str, str]:
        work_real = Path(os.path.realpath(str(workdir)))
        path_parts = [str(Path(os.path.realpath(str(venv_dir))) / "bin")] if venv_dir else []
        path_parts.extend(["/usr/local/bin", "/usr/bin", "/bin"])
        env = {
            "PATH": ":".join(path_parts),
            "HOME": str(work_real),
            "TMPDIR": str(work_real / "tmp"),
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "PYTHONUNBUFFERED": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1",
        }
        if bot_env:
            env.update({str(k): str(v) for k, v in bot_env.items()})
        return env
from worker.notebook_engine import (
    build_execution_plan,
    ensure_bot_venv,
    extract_notebook_cells,
)

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("worker.node_agent")

RUNNER_PATH = Path(__file__).resolve().parent / "runner.py"


@dataclass
class LocalBotProcess:
    bot_id: str
    job_id: str
    process: asyncio.subprocess.Process
    plan_file: Path
    pgid: int
    stdout_task: asyncio.Task[None] | None = None
    stderr_task: asyncio.Task[None] | None = None
    wait_task: asyncio.Task[None] | None = None
    log_buffer: list[dict[str, Any]] = field(default_factory=list)


class NodeAgent:
    """Federated worker node runtime communicating with the FastAPI control plane."""

    def __init__(
        self,
        *,
        control_plane_url: str,
        federation_token: str,
        node_name: str,
        region: str = "local",
        provider: str = "local",
        max_bots: int = 10,
        workspaces_dir: Path | str = "./workspaces",
        heartbeat_interval: float = 5.0,
        poll_interval: float = 2.0,
        health_port: int | None = 8080,
    ) -> None:
        self.control_plane_url = control_plane_url.rstrip("/")
        self.federation_token = federation_token
        self.node_name = node_name
        self.region = region
        self.provider = provider
        self.max_bots = max_bots
        self.workspaces_dir = Path(workspaces_dir).resolve()
        self.workspaces_dir.mkdir(parents=True, exist_ok=True)
        self.heartbeat_interval = heartbeat_interval
        self.poll_interval = poll_interval
        self.health_port = health_port

        self.node_id: str | None = None
        self.running_bots: dict[str, LocalBotProcess] = {}
        self._stop_event = asyncio.Event()
        self._http_server: asyncio.Server | None = None
        self._last_heartbeat_ok: str | None = None

        with contextlib.suppress(Exception):
            psutil.cpu_percent(interval=None)

    def _headers(self) -> dict[str, str]:
        return {"X-Federation-Token": self.federation_token}

    def collect_host_metrics(self) -> dict[str, Any]:
        """Sample host node CPU, RAM, disk, network I/O, and running bot stats via psutil."""
        vm = psutil.virtual_memory()
        try:
            disk_pct = float(psutil.disk_usage("/").percent)
        except Exception:
            disk_pct = 0.0
        disk_io = psutil.disk_io_counters()
        net_io = psutil.net_io_counters()

        bot_reports: list[dict[str, Any]] = []
        for bot_id, item in list(self.running_bots.items()):
            pid = item.process.pid
            cpu_pct = 0.0
            ram_mb = 0.0
            if pid and item.process.returncode is None:
                try:
                    proc = psutil.Process(pid)
                    cpu_pct = float(proc.cpu_percent(interval=None))
                    ram_mb = float(proc.memory_info().rss) / (1024 * 1024)
                    for ch in proc.children(recursive=True):
                        try:
                            cpu_pct += float(ch.cpu_percent(interval=None))
                            ram_mb += float(ch.memory_info().rss) / (1024 * 1024)
                        except (psutil.NoSuchProcess, psutil.AccessDenied):
                            pass
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
            bot_reports.append(
                {
                    "bot_id": bot_id,
                    "pid": pid,
                    "cpu_percent": round(cpu_pct, 2),
                    "ram_mb": round(ram_mb, 2),
                }
            )

        return {
            "cpu_percent": round(float(psutil.cpu_percent(interval=None)), 2),
            "ram_percent": round(float(vm.percent), 2),
            "ram_used_mb": round(float(vm.used) / (1024 * 1024), 2),
            "ram_total_mb": round(float(vm.total) / (1024 * 1024), 2),
            "disk_percent": round(disk_pct, 2),
            "disk_read_bytes": int(disk_io.read_bytes) if disk_io else 0,
            "disk_write_bytes": int(disk_io.write_bytes) if disk_io else 0,
            "net_sent_bytes": int(net_io.bytes_sent) if net_io else 0,
            "net_recv_bytes": int(net_io.bytes_recv) if net_io else 0,
            "active_bots": len(self.running_bots),
            "bot_reports": bot_reports,
        }

    async def start_health_server(self) -> None:
        """Start minimal HTTP `/health` server for cloud PaaS health checks."""
        if not self.health_port or self.health_port <= 0:
            return

        async def _handle_client(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            try:
                await asyncio.wait_for(reader.read(1024), timeout=2.0)
                body = json.dumps(
                    {
                        "status": "ok",
                        "node_id": self.node_id,
                        "node_name": self.node_name,
                        "provider": self.provider,
                        "region": self.region,
                        "active_bots": len(self.running_bots),
                        "last_heartbeat_at": self._last_heartbeat_ok,
                    }
                ).encode("utf-8")
                response = (
                    b"HTTP/1.1 200 OK\r\n"
                    b"Content-Type: application/json\r\n"
                    + f"Content-Length: {len(body)}\r\n".encode("ascii")
                    + b"Connection: close\r\n\r\n"
                    + body
                )
                writer.write(response)
                await writer.drain()
            except Exception as exc:
                logger.debug("Health request aborted: %s", exc)
            finally:
                writer.close()

        in_paas = bool(os.environ.get("PORT") or os.environ.get("NODE_HEALTH_PORT"))
        default_host = "0.0.0.0" if in_paas else "127.0.0.1"  # nosec B104 - PaaS/container health probe requires wildcard bind when PORT is set
        bind_host = os.environ.get("NODE_HEALTH_HOST") or default_host
        self._http_server = await asyncio.start_server(_handle_client, bind_host, self.health_port)
        logger.info("Worker health server listening on %s:%s", bind_host, self.health_port)

    async def register(self, client: httpx.AsyncClient) -> str:
        """Register this node with the control plane and return its `node_id`."""
        payload = {
            "name": self.node_name,
            "region": self.region,
            "provider": self.provider,
            "max_bots": self.max_bots,
            "capabilities": {
                "python": sys.version.split()[0],
                "platform": sys.platform,
                "engine": "ast_python_worker",
            },
        }
        resp = await client.post(
            f"{self.control_plane_url}/api/nodes/register",
            json=payload,
            headers=self._headers(),
        )
        resp.raise_for_status()
        data = resp.json()
        self.node_id = str(data["id"])
        logger.info("Registered node %s (%s)", self.node_name, self.node_id)
        return self.node_id

    async def send_heartbeat(self, client: httpx.AsyncClient) -> None:
        if not self.node_id:
            return
        metrics = self.collect_host_metrics()
        resp = await client.post(
            f"{self.control_plane_url}/api/nodes/{self.node_id}/heartbeat",
            json=metrics,
            headers=self._headers(),
        )
        resp.raise_for_status()
        self._last_heartbeat_ok = datetime.now(timezone.utc).isoformat()

    async def _report_job(
        self,
        client: httpx.AsyncClient,
        job_id: str,
        payload: dict[str, Any],
    ) -> None:
        if not self.node_id:
            return
        try:
            await client.post(
                f"{self.control_plane_url}/api/nodes/{self.node_id}/jobs/{job_id}/report",
                json=payload,
                headers=self._headers(),
            )
        except Exception as exc:
            logger.warning("Failed to report job %s: %s", job_id, exc)

    async def execute_job(self, client: httpx.AsyncClient, job: dict[str, Any]) -> None:
        """Execute a single queued start/stop/kill/run_cells job on this worker node."""
        job_id = str(job["id"])
        bot_id = str(job["bot_id"])
        action = str(job["action"])
        payload = job.get("payload") or {}

        if action in {"stop", "kill"}:
            await self.stop_bot(bot_id, force=(action == "kill"))
            await self._report_job(
                client,
                job_id,
                {"status": "completed", "bot_status": "Stopped", "exit_code": 0},
            )
            return

        if action in {"start", "restart", "run_cells"}:
            if bot_id in self.running_bots:
                await self.stop_bot(bot_id, force=False)

            try:
                nb_json = payload.get("notebook_json")
                if isinstance(nb_json, str):
                    nb_dict = json.loads(nb_json)
                elif isinstance(nb_json, dict):
                    nb_dict = nb_json
                else:
                    raise ValueError("Missing notebook_json in job payload")

                start_cell = job.get("start_cell")
                end_cell = job.get("end_cell")
                extracted = extract_notebook_cells(
                    nb_dict, start_cell=start_cell, end_cell=end_cell
                )
                bot_ws = resolve_jailed_path(self.workspaces_dir, f"bot_{bot_id}")
                bot_ws.mkdir(parents=True, exist_ok=True)
                (bot_ws / "tmp").mkdir(parents=True, exist_ok=True)

                venv_python = await asyncio.to_thread(
                    ensure_bot_venv,
                    bot_ws,
                    packages=extracted.pip_packages,
                    requirements_text=payload.get("requirements_text"),
                    pip_cache_dir=self.workspaces_dir / ".pip-cache",
                )

                ram_mb = int(payload.get("ram_limit_mb") or 512)
                limits = SandboxLimits(
                    memory_bytes=ram_mb * 1024 * 1024,
                    max_processes=64,
                    new_session=True,
                )
                plan_data = build_execution_plan(
                    bot_id=bot_id,
                    cells=extracted.cells,
                    limits=limits.model_dump(),
                )
                plan_fd, plan_path_str = tempfile.mkstemp(
                    prefix=f"plan_{bot_id}_", suffix=".json", dir=str(bot_ws / "tmp")
                )
                os.close(plan_fd)
                plan_path = Path(plan_path_str)
                plan_path.write_text(json.dumps(plan_data), encoding="utf-8")

                bot_env = dict(payload.get("env_vars") or {})
                bot_env.setdefault("BOT_ID", bot_id)
                sanitized_env = build_sanitized_env(
                    bot_env,
                    workdir=bot_ws,
                    venv_dir=bot_ws / "venv",
                )

                proc = await asyncio.create_subprocess_exec(
                    str(venv_python),
                    "-u",
                    str(RUNNER_PATH),
                    "--plan",
                    str(plan_path),
                    cwd=str(bot_ws),
                    env=sanitized_env,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    start_new_session=True,
                )
                pgid = os.getpgid(proc.pid)
                entry = LocalBotProcess(
                    bot_id=bot_id,
                    job_id=job_id,
                    process=proc,
                    plan_file=plan_path,
                    pgid=pgid,
                )
                self.running_bots[bot_id] = entry

                await self._report_job(
                    client,
                    job_id,
                    {"status": "running", "bot_status": "Online", "pid": proc.pid},
                )

                entry.stdout_task = asyncio.create_task(
                    self._stream_pipe(client, entry, proc.stdout, "stdout")
                )
                entry.stderr_task = asyncio.create_task(
                    self._stream_pipe(client, entry, proc.stderr, "stderr")
                )
                entry.wait_task = asyncio.create_task(self._monitor_exit(client, entry))
            except Exception as exc:
                await self._report_job(
                    client,
                    job_id,
                    {
                        "status": "failed",
                        "bot_status": "Crashed",
                        "exit_code": 1,
                        "error": str(exc),
                    },
                )

    async def _stream_pipe(
        self,
        client: httpx.AsyncClient,
        entry: LocalBotProcess,
        pipe: asyncio.StreamReader | None,
        stream_name: str,
    ) -> None:
        if pipe is None:
            return
        while True:
            raw_line = await pipe.readline()
            if not raw_line:
                break
            text = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
            await self._report_job(
                client,
                entry.job_id,
                {
                    "status": "running",
                    "logs": [
                        {
                            "stream": stream_name,
                            "level": "ERROR" if stream_name == "stderr" else "INFO",
                            "message": text,
                        }
                    ],
                },
            )

    async def _monitor_exit(self, client: httpx.AsyncClient, entry: LocalBotProcess) -> None:
        rc = await entry.process.wait()
        if entry.stdout_task:
            await entry.stdout_task
        if entry.stderr_task:
            await entry.stderr_task
        self.running_bots.pop(entry.bot_id, None)
        try:
            entry.plan_file.unlink(missing_ok=True)
        except OSError:
            pass
        status_str = "Stopped" if rc == 0 else "Crashed"
        await self._report_job(
            client,
            entry.job_id,
            {
                "status": "completed" if rc == 0 else "failed",
                "bot_status": status_str,
                "exit_code": rc,
                "error": None if rc == 0 else f"Process exited with code {rc}",
            },
        )

    async def stop_bot(self, bot_id: str, *, force: bool = False, timeout: float = 5.0) -> None:
        entry = self.running_bots.pop(bot_id, None)
        if entry is None:
            return
        proc = entry.process
        if proc.returncode is None:
            sig = signal.SIGKILL if force else signal.SIGTERM
            try:
                os.killpg(entry.pgid, sig)
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                try:
                    os.killpg(entry.pgid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await proc.wait()
        for t in (entry.stdout_task, entry.stderr_task, entry.wait_task):
            if t and not t.done():
                t.cancel()
        try:
            entry.plan_file.unlink(missing_ok=True)
        except OSError:
            pass

    async def poll_and_process_once(self, client: httpx.AsyncClient) -> int:
        if not self.node_id:
            return 0
        resp = await client.get(
            f"{self.control_plane_url}/api/nodes/{self.node_id}/jobs",
            headers=self._headers(),
        )
        resp.raise_for_status()
        jobs = resp.json()
        for job in jobs:
            await self.execute_job(client, job)
        return len(jobs)

    async def run(self) -> None:
        await self.start_health_server()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, self._stop_event.set)
            except NotImplementedError:
                pass

        async with httpx.AsyncClient(timeout=15.0) as client:
            while not self._stop_event.is_set():
                try:
                    if not self.node_id:
                        await self.register(client)
                    await self.send_heartbeat(client)
                    await self.poll_and_process_once(client)
                except Exception as exc:
                    logger.warning("Node agent cycle error: %s", exc)
                    if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 404:
                        self.node_id = None

                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=self.poll_interval)
                except asyncio.TimeoutError:
                    continue

        # Graceful cleanup of all managed bot process groups
        for bot_id in list(self.running_bots.keys()):
            await self.stop_bot(bot_id, force=False)
        if self._http_server is not None:
            self._http_server.close()
            await self._http_server.wait_closed()


def main() -> None:
    health_port_raw = os.environ.get("PORT") or os.environ.get("NODE_HEALTH_PORT") or "8080"
    agent = NodeAgent(
        control_plane_url=os.environ.get("CONTROL_PLANE_URL", "http://127.0.0.1:8000"),
        federation_token=os.environ.get("FEDERATION_TOKEN", ""),
        node_name=os.environ.get("NODE_NAME", f"worker-{uuid.uuid4().hex[:6]}"),
        region=os.environ.get("NODE_REGION", "local"),
        provider=os.environ.get("NODE_PROVIDER", "local"),
        max_bots=int(os.environ.get("NODE_MAX_BOTS", "10")),
        workspaces_dir=os.environ.get("WORKSPACES_DIR", "./workspaces"),
        heartbeat_interval=float(os.environ.get("NODE_HEARTBEAT_INTERVAL_SECONDS", "5")),
        poll_interval=float(os.environ.get("NODE_POLL_INTERVAL_SECONDS", "2")),
        health_port=int(health_port_raw) if int(health_port_raw) > 0 else None,
    )
    asyncio.run(agent.run())


if __name__ == "__main__":
    main()
