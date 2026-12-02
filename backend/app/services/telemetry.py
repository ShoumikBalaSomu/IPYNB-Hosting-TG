"""Real-time host & per-bot resource telemetry, time-series storage, and threshold alerting."""

from __future__ import annotations

import contextlib
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import psutil
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import AlertRule, Bot, MetricSample, WorkerNode
from .events import EventBus
from .uptime import open_incident, resolve_open_incidents

logger = logging.getLogger(__name__)


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


class TelemetryService:
    """Collects psutil host/process metrics, persists time-series rows, and evaluates alerts."""

    def __init__(self, event_bus: EventBus) -> None:
        self._event_bus = event_bus
        self._last_io_ts: float | None = None
        self._last_disk_read: int = 0
        self._last_disk_write: int = 0
        self._last_net_rx: int = 0
        self._last_net_tx: int = 0
        self._proc_cache: dict[tuple[str, int], psutil.Process] = {}
        self._breach_since: dict[tuple[str, str], datetime] = {}

        # Prime cpu_percent baseline so first real sample is meaningful
        with contextlib.suppress(Exception):
            psutil.cpu_percent(interval=None)

    def sample_host(self) -> dict[str, Any]:
        """Read current host CPU, RAM, disk, and delta disk/net I/O rates."""
        now_mono = time.monotonic()
        cpu_pct = float(psutil.cpu_percent(interval=None))
        vm = psutil.virtual_memory()
        try:
            disk = psutil.disk_usage("/")
            disk_pct = float(disk.percent)
        except Exception:
            disk_pct = 0.0

        disk_io = psutil.disk_io_counters()
        net_io = psutil.net_io_counters()
        disk_read = int(disk_io.read_bytes) if disk_io else 0
        disk_write = int(disk_io.write_bytes) if disk_io else 0
        net_tx = int(net_io.bytes_sent) if net_io else 0
        net_rx = int(net_io.bytes_recv) if net_io else 0

        disk_read_bps = 0.0
        disk_write_bps = 0.0
        net_rx_bps = 0.0
        net_tx_bps = 0.0

        if self._last_io_ts is not None:
            dt = max(now_mono - self._last_io_ts, 0.1)
            disk_read_bps = max(0.0, (disk_read - self._last_disk_read) / dt)
            disk_write_bps = max(0.0, (disk_write - self._last_disk_write) / dt)
            net_rx_bps = max(0.0, (net_rx - self._last_net_rx) / dt)
            net_tx_bps = max(0.0, (net_tx - self._last_net_tx) / dt)

        self._last_io_ts = now_mono
        self._last_disk_read = disk_read
        self._last_disk_write = disk_write
        self._last_net_rx = net_rx
        self._last_net_tx = net_tx

        return {
            "cpu_percent": round(cpu_pct, 2),
            "ram_percent": round(float(vm.percent), 2),
            "ram_used_mb": round(float(vm.used) / (1024 * 1024), 2),
            "ram_total_mb": round(float(vm.total) / (1024 * 1024), 2),
            "disk_percent": round(disk_pct, 2),
            "disk_read_bytes": disk_read,
            "disk_write_bytes": disk_write,
            "net_sent_bytes": net_tx,
            "net_recv_bytes": net_rx,
            "disk_read_bps": round(disk_read_bps, 2),
            "disk_write_bps": round(disk_write_bps, 2),
            "net_rx_bps": round(net_rx_bps, 2),
            "net_tx_bps": round(net_tx_bps, 2),
        }

    def sample_process(self, bot_id: str, pid: int | None) -> tuple[float, float]:
        """Return `(cpu_percent, rss_mb)` for a bot PID and its child processes."""
        if not pid or pid <= 0:
            return 0.0, 0.0

        key = (bot_id, pid)
        proc = self._proc_cache.get(key)
        try:
            if proc is None or not proc.is_running():
                proc = psutil.Process(pid)
                proc.cpu_percent(interval=None)
                self._proc_cache[key] = proc

            procs = [proc]
            try:
                procs.extend(proc.children(recursive=True))
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

            total_cpu = 0.0
            total_rss = 0
            for p in procs:
                try:
                    total_cpu += float(p.cpu_percent(interval=None))
                    total_rss += int(p.memory_info().rss)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
            return round(total_cpu, 2), round(total_rss / (1024 * 1024), 2)
        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
            self._proc_cache.pop(key, None)
            return 0.0, 0.0

    def forget_process(self, bot_id: str, pid: int | None = None) -> None:
        """Drop cached psutil Process handles after a bot stops."""
        for key in list(self._proc_cache.keys()):
            if key[0] == bot_id and (pid is None or key[1] == pid):
                self._proc_cache.pop(key, None)

    async def collect_and_record(
        self,
        session: AsyncSession,
        local_node_id: str,
        retention_hours: int = 168,
        webhook_dispatcher: Any = None,
    ) -> dict[str, Any]:
        """Sample local host + running local bots, persist time-series, and evaluate alerts."""
        now = datetime.now(timezone.utc)
        host_stats = self.sample_host()

        node = await session.get(WorkerNode, local_node_id)
        if node is not None:
            node.cpu_percent = host_stats["cpu_percent"]
            node.ram_percent = host_stats["ram_percent"]
            node.ram_used_mb = host_stats["ram_used_mb"]
            node.ram_total_mb = host_stats["ram_total_mb"]
            node.disk_percent = host_stats["disk_percent"]
            node.disk_read_bytes = host_stats["disk_read_bytes"]
            node.disk_write_bytes = host_stats["disk_write_bytes"]
            node.net_sent_bytes = host_stats["net_sent_bytes"]
            node.net_recv_bytes = host_stats["net_recv_bytes"]
            node.status = "Online"
            node.last_heartbeat_at = now

            session.add(
                MetricSample(
                    scope="node",
                    target_id=node.id,
                    cpu_percent=host_stats["cpu_percent"],
                    ram_percent=host_stats["ram_percent"],
                    ram_mb=host_stats["ram_used_mb"],
                    disk_read_bps=host_stats["disk_read_bps"],
                    disk_write_bps=host_stats["disk_write_bps"],
                    net_rx_bps=host_stats["net_rx_bps"],
                    net_tx_bps=host_stats["net_tx_bps"],
                    recorded_at=now,
                )
            )

        # Sample running bots assigned to local node (or local PIDs)
        bots_res = await session.execute(select(Bot))
        all_bots = list(bots_res.scalars().all())
        local_active = 0
        total_ram = max(host_stats["ram_total_mb"], 1.0)

        for bot in all_bots:
            if bot.assigned_node_id == local_node_id and bot.status in {
                "Online",
                "Starting",
                "Degraded/Restarting",
            }:
                local_active += 1
                if bot.pid:
                    cpu_pct, ram_mb = self.sample_process(bot.id, bot.pid)
                    bot.cpu_percent = cpu_pct
                    bot.ram_mb = ram_mb
                    bot.last_heartbeat_at = now
                    session.add(
                        MetricSample(
                            scope="bot",
                            target_id=bot.id,
                            cpu_percent=cpu_pct,
                            ram_percent=round(min(100.0, (ram_mb / total_ram) * 100.0), 2),
                            ram_mb=ram_mb,
                            recorded_at=now,
                        )
                    )
            elif bot.status in {"Stopped", "Crashed"}:
                bot.cpu_percent = 0.0
                bot.ram_mb = 0.0

        if node is not None:
            node.active_bots = local_active

        await self.evaluate_alert_rules(session, now=now, webhook_dispatcher=webhook_dispatcher)

        # Prune expired telemetry samples occasionally
        cutoff = now - timedelta(hours=retention_hours)
        await session.execute(delete(MetricSample).where(MetricSample.recorded_at < cutoff))
        await session.commit()

        await self._event_bus.publish(
            "global:metrics",
            "metrics.sample",
            {
                "node_id": local_node_id,
                "host": host_stats,
                "active_bots": local_active,
            },
        )
        return host_stats

    async def evaluate_alert_rules(
        self,
        session: AsyncSession,
        now: datetime | None = None,
        webhook_dispatcher: Any = None,
    ) -> list[dict[str, Any]]:
        """Evaluate enabled AlertRules against current node and bot metrics."""
        now = now or datetime.now(timezone.utc)
        rules_res = await session.execute(select(AlertRule).where(AlertRule.enabled.is_(True)))
        rules = list(rules_res.scalars().all())
        if not rules:
            return []

        nodes = list((await session.execute(select(WorkerNode))).scalars().all())
        bots = list((await session.execute(select(Bot))).scalars().all())
        triggered: list[dict[str, Any]] = []

        for rule in rules:
            targets: list[tuple[str, str, str, float]] = []
            if rule.target_type in ("node", "all"):
                for n in nodes:
                    if rule.target_id and n.id != rule.target_id:
                        continue
                    val = float(getattr(n, rule.metric, 0.0) or 0.0)
                    targets.append(("node", n.id, n.name, val))
            if rule.target_type in ("bot", "all"):
                for b in bots:
                    if rule.target_id and b.id != rule.target_id:
                        continue
                    if b.status not in {"Online", "Starting", "Degraded/Restarting"}:
                        continue
                    if rule.metric == "ram_percent":
                        val = round((b.ram_mb / max(b.ram_limit_mb, 1)) * 100.0, 2)
                    else:
                        val = float(getattr(b, rule.metric, 0.0) or 0.0)
                    targets.append(("bot", b.id, b.name, val))

            for t_type, t_id, t_name, value in targets:
                key = (rule.id, f"{t_type}:{t_id}")
                if value >= rule.threshold:
                    first_seen = self._breach_since.setdefault(key, now)
                    elapsed = (now - first_seen).total_seconds()
                    if elapsed >= rule.duration_seconds:
                        title = f"Threshold exceeded: {rule.name}"
                        detail = (
                            f"{t_type} '{t_name}' reported {rule.metric}={value:.2f} "
                            f"(threshold {rule.threshold:.2f})."
                        )
                        explanation = (
                            f"Resource monitor detected {rule.metric} at {value:.2f}, above the "
                            f"configured alert threshold of {rule.threshold:.2f}."
                        )
                        inc, created = await open_incident(
                            session=session,
                            target_type="threshold",
                            target_id=t_id,
                            target_name=t_name,
                            severity="warning",
                            title=title,
                            detail=detail,
                            explanation=explanation,
                        )
                        if created:
                            triggered.append(
                                {
                                    "rule_id": rule.id,
                                    "incident_id": inc.id,
                                    "target_name": t_name,
                                    "metric": rule.metric,
                                    "value": value,
                                    "threshold": rule.threshold,
                                }
                            )
                            await self._event_bus.publish(
                                "global:status",
                                "threshold.exceeded",
                                triggered[-1],
                            )
                            if webhook_dispatcher is not None:
                                await webhook_dispatcher.dispatch(
                                    session,
                                    "threshold.exceeded",
                                    {
                                        "title": title,
                                        "detail": detail,
                                        "target_name": t_name,
                                        "metric": rule.metric,
                                        "value": value,
                                        "threshold": rule.threshold,
                                    },
                                )
                else:
                    self._breach_since.pop(key, None)
                    await resolve_open_incidents(
                        session,
                        target_type="threshold",
                        target_id=t_id,
                        title_prefix=f"Threshold exceeded: {rule.name}",
                    )
        return triggered
