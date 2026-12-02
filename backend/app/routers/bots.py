"""Bot lifecycle, upload, Git import, cell-range execution, schedules, env vars, and live logs."""

from __future__ import annotations

import asyncio
import contextlib
import json
import shutil
import sys
from collections.abc import AsyncIterable
from pathlib import Path
from typing import Annotated, Any

from apscheduler.triggers.cron import CronTrigger
from fastapi import (
    APIRouter,
    File,
    Form,
    Query,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.responses import PlainTextResponse
from fastapi.sse import EventSourceResponse, ServerSentEvent
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..deps import (
    DbDep,
    OperatorUserDep,
    RuntimeDep,
    ViewerUserDep,
    authenticate_websocket,
    client_ip_from_request,
)
from ..models import Bot, BotEnvVar, BotLog, NotebookVersion
from ..schemas import (
    BotAccessUpdateRequest,
    BotCreateGitRequest,
    BotLogResponse,
    BotPolicyUpdateRequest,
    BotResponse,
    BotRunRequest,
    BotScheduleRequest,
    EnvVarResponse,
    EnvVarRevealResponse,
    EnvVarSetRequest,
    TelegramBotInfoResponse,
    TelegramBotSettingsUpdateRequest,
)
from ..security import (
    NotebookValidationError,
    VaultError,
    mask_secret,
    resolve_jailed_path,
    scan_notebook,
    validate_env_key_name,
    validate_notebook_bytes,
)
from ..services.audit_service import append_audit_log
from ..services.errors import ApiError, explain_error_text
from ..services.git_import import GitImportError, import_notebook_from_git
from ..services.uptime import calculate_uptime_summary

_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from worker.notebook_engine import (  # noqa: E402
    extract_notebook_cells,
    parse_notebook_cells_for_view,
    parse_requirements_packages,
)

router = APIRouter(prefix="/api/bots", tags=["bots"])
ws_router = APIRouter(tags=["ws-logs"])


async def _read_upload_bounded(upload: UploadFile, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ApiError(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=f"Upload exceeds maximum allowed size of {max_bytes} bytes.",
                explanation=(
                    f"The uploaded file is larger than the configured {max_bytes // (1024 * 1024)} MiB "
                    "notebook limit."
                ),
                code="upload_too_large",
            )
        chunks.append(chunk)
    return b"".join(chunks)


async def serialize_bot(session: AsyncSession, bot: Bot) -> BotResponse:
    """Serialize a Bot ORM row enriched with uptime stats and active AST risk info."""
    uptime = await calculate_uptime_summary(session, "bot", bot.id)
    ast_risk: str | None = None
    ast_count = 0
    if bot.active_version_id:
        ver = await session.get(NotebookVersion, bot.active_version_id)
        if ver is not None:
            ast_risk = ver.ast_risk_level
            ast_count = len(ver.ast_findings or [])

    data = BotResponse.model_validate(bot)
    data.uptime = uptime
    data.ast_risk_level = ast_risk
    data.ast_warning_count = ast_count
    return data


async def _create_bot_and_initial_version(
    *,
    session: AsyncSession,
    runtime: RuntimeDep,
    bot_name: str,
    description: str,
    owner_id: str,
    source_type: str,
    raw_bytes: bytes,
    filename: str,
    requirements_bytes: bytes | None = None,
    git_url: str | None = None,
    git_branch: str | None = None,
    git_subpath: str | None = None,
    preferred_node_id: str | None = None,
) -> Bot:
    existing = (await session.execute(select(Bot).where(Bot.name == bot_name))).scalar_one_or_none()
    if existing is not None:
        raise ApiError(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A bot named '{bot_name}' already exists.",
            explanation="Choose a unique bot name or upload a new version on the existing bot.",
            code="bot_name_exists",
        )

    try:
        validated = validate_notebook_bytes(
            raw_bytes,
            filename=filename,
            max_bytes=runtime.settings.max_upload_bytes,
        )
    except NotebookValidationError as exc:
        raise ApiError(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
            explanation=explain_error_text(str(exc)),
            code="invalid_notebook",
        ) from exc

    scan_report = scan_notebook(validated.notebook)
    cells_view = parse_notebook_cells_for_view(validated.notebook)

    detected_packages: list[str] = []
    try:
        extracted = extract_notebook_cells(validated.notebook)
        detected_packages.extend(extracted.pip_packages)
    except SyntaxError:
        pass
    if requirements_bytes:
        detected_packages.extend(
            parse_requirements_packages(requirements_bytes.decode("utf-8", errors="replace"))
        )
    detected_packages = list(dict.fromkeys(detected_packages))

    bot = Bot(
        name=bot_name,
        description=description,
        owner_id=owner_id,
        source_type=source_type,
        git_url=git_url,
        git_branch=git_branch,
        git_subpath=git_subpath,
        assigned_node_id=preferred_node_id or runtime.local_node_id,
        preferred_node_id=preferred_node_id,
        status="Stopped",
        desired_state="stopped",
        ram_limit_mb=runtime.settings.sandbox_max_memory_mb,
    )
    session.add(bot)
    await session.flush()

    bot_ws = resolve_jailed_path(runtime.settings.workspaces_dir, bot.id)
    versions_dir = resolve_jailed_path(bot_ws, "versions")
    versions_dir.mkdir(parents=True, exist_ok=True)
    v1_path = resolve_jailed_path(versions_dir, "v1.ipynb")
    raw_json_str = json.dumps(validated.notebook)
    v1_path.write_text(raw_json_str, encoding="utf-8")

    if requirements_bytes:
        req_path = resolve_jailed_path(bot_ws, "requirements.txt")
        req_path.write_bytes(requirements_bytes)

    version = NotebookVersion(
        bot_id=bot.id,
        version_number=1,
        filename=validated.filename,
        sha256=validated.sha256,
        size_bytes=validated.byte_size,
        cell_count=validated.cell_count,
        cells_json=cells_view,
        raw_ipynb_path=str(v1_path),
        raw_ipynb_json=raw_json_str,
        detected_packages=detected_packages,
        ast_findings=scan_report.to_dict().get("findings", []),
        ast_risk_level=(
            scan_report.highest_severity.value if scan_report.highest_severity else "none"
        ),
        created_by=owner_id,
        commit_message="Initial upload" if source_type == "upload" else f"Imported from {git_url}",
    )
    session.add(version)
    await session.flush()
    bot.active_version_id = version.id
    return bot


@router.get("", response_model=list[BotResponse])
async def list_bots(_user: ViewerUserDep, db: DbDep) -> list[BotResponse]:
    """List all hosted IPYNB bots with uptime and AST scan risk summary."""
    rows = (await db.execute(select(Bot).order_by(Bot.created_at.desc()))).scalars().all()
    return [await serialize_bot(db, b) for b in rows]


@router.post("/upload", response_model=BotResponse, status_code=status.HTTP_201_CREATED)
async def upload_bot(
    request: Request,
    user: OperatorUserDep,
    db: DbDep,
    runtime: RuntimeDep,
    file: Annotated[UploadFile, File()],
    name: Annotated[str | None, Form()] = None,
    description: Annotated[str, Form()] = "",
    preferred_node_id: Annotated[str | None, Form()] = None,
    requirements_file: Annotated[UploadFile | None, File()] = None,
) -> BotResponse:
    """Upload a `.ipynb` notebook (and optional `requirements.txt`) to create a bot."""
    raw_bytes = await _read_upload_bounded(file, runtime.settings.max_upload_bytes)
    req_bytes = (
        await _read_upload_bounded(requirements_file, 256 * 1024)
        if requirements_file is not None
        else None
    )
    inferred_name = Path(file.filename or "bot.ipynb").stem
    bot_name = (name or inferred_name).strip()
    if len(bot_name) < 2:
        bot_name = f"bot-{inferred_name or 'notebook'}"

    bot = await _create_bot_and_initial_version(
        session=db,
        runtime=runtime,
        bot_name=bot_name,
        description=description,
        owner_id=user.id,
        source_type="upload",
        raw_bytes=raw_bytes,
        filename=file.filename or "notebook.ipynb",
        requirements_bytes=req_bytes,
        preferred_node_id=preferred_node_id,
    )
    await append_audit_log(
        db,
        actor_id=user.id,
        actor_username=user.username,
        actor_role=user.role,
        action="bot.uploaded",
        resource_type="bot",
        resource_id=bot.id,
        ip_address=client_ip_from_request(request),
        details={"name": bot.name, "filename": file.filename},
    )
    await db.commit()
    await db.refresh(bot)
    return await serialize_bot(db, bot)


@router.post("/import-git", response_model=BotResponse, status_code=status.HTTP_201_CREATED)
async def import_git_bot(
    payload: BotCreateGitRequest,
    request: Request,
    user: OperatorUserDep,
    db: DbDep,
    runtime: RuntimeDep,
) -> BotResponse:
    """Import a `.ipynb` bot from an SSRF-validated Git repository or raw HTTPS URL."""
    try:
        filename, ipynb_bytes, req_bytes = await import_notebook_from_git(
            payload.git_url,
            branch=payload.git_branch,
            subpath=payload.git_subpath,
            allow_http=runtime.settings.webhook_allow_http,
            max_bytes=runtime.settings.max_upload_bytes,
        )
    except GitImportError as exc:
        raise ApiError(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
            explanation=explain_error_text(str(exc)),
            code="git_import_failed",
        ) from exc

    bot = await _create_bot_and_initial_version(
        session=db,
        runtime=runtime,
        bot_name=payload.name.strip(),
        description=payload.description,
        owner_id=user.id,
        source_type="git",
        raw_bytes=ipynb_bytes,
        filename=filename,
        requirements_bytes=req_bytes,
        git_url=payload.git_url,
        git_branch=payload.git_branch,
        git_subpath=payload.git_subpath,
        preferred_node_id=payload.preferred_node_id,
    )
    await append_audit_log(
        db,
        actor_id=user.id,
        actor_username=user.username,
        actor_role=user.role,
        action="bot.imported_git",
        resource_type="bot",
        resource_id=bot.id,
        ip_address=client_ip_from_request(request),
        details={"name": bot.name, "git_url": payload.git_url},
    )
    await db.commit()
    await db.refresh(bot)
    return await serialize_bot(db, bot)


@router.get("/{bot_id}", response_model=BotResponse)
async def get_bot(bot_id: str, _user: ViewerUserDep, db: DbDep) -> BotResponse:
    """Fetch a single bot's status, configuration, and uptime summary."""
    bot = await db.get(Bot, bot_id)
    if bot is None:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Bot {bot_id!r} not found.",
            explanation="The requested bot does not exist or has been deleted.",
            code="bot_not_found",
        )
    return await serialize_bot(db, bot)


@router.delete("/{bot_id}")
async def delete_bot(
    bot_id: str,
    request: Request,
    user: OperatorUserDep,
    db: DbDep,
    runtime: RuntimeDep,
) -> dict[str, str]:
    """Stop and permanently delete a bot, its schedule, logs, secrets, and workspace."""
    bot = await db.get(Bot, bot_id)
    if bot is None:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Bot {bot_id!r} not found.",
            explanation="The requested bot does not exist.",
            code="bot_not_found",
        )
    runtime.scheduler.remove_bot_job(bot.id)
    await runtime.supervisor.stop_bot(bot.id, force=True, timeout=2.0)

    bot_name = bot.name
    await db.delete(bot)
    await append_audit_log(
        db,
        actor_id=user.id,
        actor_username=user.username,
        actor_role=user.role,
        action="bot.deleted",
        resource_type="bot",
        resource_id=bot_id,
        ip_address=client_ip_from_request(request),
        details={"name": bot_name},
    )
    await db.commit()

    with contextlib.suppress(OSError):
        bot_ws = resolve_jailed_path(runtime.settings.workspaces_dir, bot_id)
        shutil.rmtree(bot_ws, ignore_errors=True)
    return {"status": "deleted", "bot_id": bot_id}


async def _require_bot(db: AsyncSession, bot_id: str) -> Bot:
    bot = await db.get(Bot, bot_id)
    if bot is None:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Bot {bot_id!r} not found.",
            explanation="The requested bot does not exist.",
            code="bot_not_found",
        )
    return bot


@router.post("/{bot_id}/start", response_model=BotResponse)
async def start_bot(
    bot_id: str,
    request: Request,
    user: OperatorUserDep,
    db: DbDep,
    runtime: RuntimeDep,
    payload: BotRunRequest | None = None,
) -> BotResponse:
    """Start a bot (full notebook or optional cell range)."""
    await _require_bot(db, bot_id)
    run_req = payload or BotRunRequest()
    try:
        bot = await runtime.supervisor.start_bot(
            bot_id,
            run_mode=run_req.run_mode,
            start_cell=run_req.start_cell,
            end_cell=run_req.end_cell,
            node_id=run_req.node_id,
        )
    except ValueError as exc:
        raise ApiError(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
            explanation=explain_error_text(str(exc)),
            code="start_failed",
        ) from exc
    except Exception as exc:
        raise ApiError(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
            explanation=explain_error_text(str(exc)),
            code="start_failed",
        ) from exc

    await append_audit_log(
        db,
        actor_id=user.id,
        actor_username=user.username,
        actor_role=user.role,
        action="bot.started",
        resource_type="bot",
        resource_id=bot_id,
        ip_address=client_ip_from_request(request),
        details={"run_mode": run_req.run_mode, "start_cell": run_req.start_cell, "end_cell": run_req.end_cell},
    )
    await db.commit()
    return await serialize_bot(db, bot)


@router.post("/{bot_id}/stop", response_model=BotResponse)
async def stop_bot(
    bot_id: str,
    request: Request,
    user: OperatorUserDep,
    db: DbDep,
    runtime: RuntimeDep,
) -> BotResponse:
    """Gracefully stop a bot via SIGTERM -> timeout -> SIGKILL."""
    await _require_bot(db, bot_id)
    bot = await runtime.supervisor.stop_bot(bot_id, force=False)
    await append_audit_log(
        db,
        actor_id=user.id,
        actor_username=user.username,
        actor_role=user.role,
        action="bot.stopped",
        resource_type="bot",
        resource_id=bot_id,
        ip_address=client_ip_from_request(request),
    )
    await db.commit()
    return await serialize_bot(db, bot)


@router.post("/{bot_id}/restart", response_model=BotResponse)
async def restart_bot(
    bot_id: str,
    request: Request,
    user: OperatorUserDep,
    db: DbDep,
    runtime: RuntimeDep,
) -> BotResponse:
    """Restart a bot cleanly."""
    await _require_bot(db, bot_id)
    bot = await runtime.supervisor.restart_bot(bot_id)
    await append_audit_log(
        db,
        actor_id=user.id,
        actor_username=user.username,
        actor_role=user.role,
        action="bot.restarted",
        resource_type="bot",
        resource_id=bot_id,
        ip_address=client_ip_from_request(request),
    )
    await db.commit()
    return await serialize_bot(db, bot)


@router.post("/{bot_id}/kill", response_model=BotResponse)
async def kill_bot(
    bot_id: str,
    request: Request,
    user: OperatorUserDep,
    db: DbDep,
    runtime: RuntimeDep,
) -> BotResponse:
    """Force-kill a bot immediately via SIGKILL."""
    await _require_bot(db, bot_id)
    bot = await runtime.supervisor.stop_bot(bot_id, force=True)
    await append_audit_log(
        db,
        actor_id=user.id,
        actor_username=user.username,
        actor_role=user.role,
        action="bot.killed",
        resource_type="bot",
        resource_id=bot_id,
        ip_address=client_ip_from_request(request),
    )
    await db.commit()
    return await serialize_bot(db, bot)


@router.post("/{bot_id}/run-cells", response_model=BotResponse)
async def run_bot_cell_range(
    bot_id: str,
    payload: BotRunRequest,
    request: Request,
    user: OperatorUserDep,
    db: DbDep,
    runtime: RuntimeDep,
) -> BotResponse:
    """Execute a specific notebook cell range (`start_cell`..`end_cell`) for a bot."""
    bot_row = await _require_bot(db, bot_id)
    if payload.start_cell is None or payload.end_cell is None or payload.start_cell > payload.end_cell:
        raise ApiError(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Both start_cell and end_cell must be provided with start_cell <= end_cell.",
            explanation="Specify a valid inclusive 0-based cell range (for example, cells 1 to 2).",
            code="invalid_cell_range",
        )
    if bot_row.active_version_id:
        ver = await db.get(NotebookVersion, bot_row.active_version_id)
        if ver is not None and payload.end_cell >= ver.cell_count:
            raise ApiError(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"end_cell={payload.end_cell} out of range (notebook has {ver.cell_count} cells).",
                explanation=f"Valid cell indices for this notebook are 0 to {ver.cell_count - 1}.",
                code="invalid_cell_range",
            )

    bot = await runtime.supervisor.start_bot(
        bot_id,
        run_mode="cell_range",
        start_cell=payload.start_cell,
        end_cell=payload.end_cell,
        node_id=payload.node_id,
    )
    await append_audit_log(
        db,
        actor_id=user.id,
        actor_username=user.username,
        actor_role=user.role,
        action="bot.run_cells",
        resource_type="bot",
        resource_id=bot_id,
        ip_address=client_ip_from_request(request),
        details={"start_cell": payload.start_cell, "end_cell": payload.end_cell},
    )
    await db.commit()
    return await serialize_bot(db, bot)


@router.patch("/{bot_id}/policy", response_model=BotResponse)
async def update_bot_policy(
    bot_id: str,
    payload: BotPolicyUpdateRequest,
    request: Request,
    user: OperatorUserDep,
    db: DbDep,
) -> BotResponse:
    """Update restart policy, exponential backoff bounds, resource caps, or preferred node."""
    bot = await _require_bot(db, bot_id)
    if payload.restart_policy is not None:
        bot.restart_policy = payload.restart_policy
    if payload.max_restarts is not None:
        bot.max_restarts = payload.max_restarts
    if payload.backoff_base_seconds is not None:
        bot.backoff_base_seconds = payload.backoff_base_seconds
    if payload.backoff_max_seconds is not None:
        bot.backoff_max_seconds = payload.backoff_max_seconds
    if payload.ram_limit_mb is not None:
        bot.ram_limit_mb = payload.ram_limit_mb
    if payload.cpu_limit_percent is not None:
        bot.cpu_limit_percent = payload.cpu_limit_percent
    if payload.preferred_node_id is not None:
        bot.preferred_node_id = payload.preferred_node_id

    await append_audit_log(
        db,
        actor_id=user.id,
        actor_username=user.username,
        actor_role=user.role,
        action="bot.policy_updated",
        resource_type="bot",
        resource_id=bot.id,
        ip_address=client_ip_from_request(request),
        details=payload.model_dump(exclude_none=True),
    )
    await db.commit()
    await db.refresh(bot)
    return await serialize_bot(db, bot)


@router.put("/{bot_id}/schedule", response_model=BotResponse)
async def update_bot_schedule(
    bot_id: str,
    payload: BotScheduleRequest,
    request: Request,
    user: OperatorUserDep,
    db: DbDep,
    runtime: RuntimeDep,
) -> BotResponse:
    """Configure or disable a cron/interval APScheduler job for a bot."""
    bot = await _require_bot(db, bot_id)
    if payload.enabled:
        if not payload.cron and not payload.interval_seconds:
            raise ApiError(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Provide either a cron expression or interval_seconds when enabling a schedule.",
                explanation="Specify e.g. cron='*/5 * * * *' or interval_seconds=60.",
                code="invalid_schedule",
            )
        if payload.cron:
            try:
                CronTrigger.from_crontab(payload.cron.strip())
            except ValueError as exc:
                raise ApiError(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Invalid cron expression: {exc}",
                    explanation="Use standard 5-field crontab syntax such as '*/5 * * * *'.",
                    code="invalid_cron",
                ) from exc

    bot.schedule_enabled = payload.enabled
    bot.schedule_cron = payload.cron.strip() if payload.cron else None
    bot.schedule_interval_seconds = payload.interval_seconds
    bot.run_mode = payload.run_mode
    bot.start_cell = payload.start_cell
    bot.end_cell = payload.end_cell
    bot.next_run_at = runtime.scheduler.sync_bot_job(bot)

    await append_audit_log(
        db,
        actor_id=user.id,
        actor_username=user.username,
        actor_role=user.role,
        action="bot.schedule_updated",
        resource_type="bot",
        resource_id=bot.id,
        ip_address=client_ip_from_request(request),
        details=payload.model_dump(),
    )
    await db.commit()
    await db.refresh(bot)
    return await serialize_bot(db, bot)


# ---------------------------------------------------------------------------
# Encrypted Per-Bot Environment Variables
# ---------------------------------------------------------------------------


@router.get("/{bot_id}/env", response_model=list[EnvVarResponse])
async def list_bot_env(bot_id: str, _user: ViewerUserDep, db: DbDep) -> list[EnvVarResponse]:
    """List encrypted bot environment variables (values are always masked)."""
    await _require_bot(db, bot_id)
    rows = (
        await db.execute(
            select(BotEnvVar).where(BotEnvVar.bot_id == bot_id).order_by(BotEnvVar.key.asc())
        )
    ).scalars().all()
    return [
        EnvVarResponse(
            id=r.id,
            bot_id=r.bot_id,
            key=r.key,
            masked_value=r.masked_preview,
            key_version=r.key_version,
            updated_at=r.updated_at,
        )
        for r in rows
    ]


@router.put("/{bot_id}/env", response_model=EnvVarResponse)
async def set_bot_env(
    bot_id: str,
    payload: EnvVarSetRequest,
    request: Request,
    user: OperatorUserDep,
    db: DbDep,
    runtime: RuntimeDep,
) -> EnvVarResponse:
    """Encrypt and store/update an environment variable using AES-256-GCM bound to bot_id:key."""
    await _require_bot(db, bot_id)
    try:
        clean_key = validate_env_key_name(payload.key)
        encrypted = runtime.vault.encrypt(bot_id, clean_key, payload.value)
    except VaultError as exc:
        raise ApiError(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
            explanation="Use valid uppercase/alphanumeric env names and avoid reserved loader keys.",
            code="invalid_env_var",
        ) from exc

    masked = mask_secret(payload.value)
    row = (
        await db.execute(
            select(BotEnvVar).where(BotEnvVar.bot_id == bot_id, BotEnvVar.key == clean_key)
        )
    ).scalar_one_or_none()
    if row is None:
        row = BotEnvVar(
            bot_id=bot_id,
            key=clean_key,
            encrypted_value=encrypted,
            masked_preview=masked,
        )
        db.add(row)
    else:
        row.encrypted_value = encrypted
        row.masked_preview = masked

    await append_audit_log(
        db,
        actor_id=user.id,
        actor_username=user.username,
        actor_role=user.role,
        action="bot.env_set",
        resource_type="bot_env",
        resource_id=bot_id,
        ip_address=client_ip_from_request(request),
        details={"key": clean_key},
    )
    await db.commit()
    await db.refresh(row)
    return EnvVarResponse(
        id=row.id,
        bot_id=row.bot_id,
        key=row.key,
        masked_value=row.masked_preview,
        key_version=row.key_version,
        updated_at=row.updated_at,
    )


@router.post("/{bot_id}/env/{key}/reveal", response_model=EnvVarRevealResponse)
async def reveal_bot_env(
    bot_id: str,
    key: str,
    request: Request,
    user: OperatorUserDep,
    db: DbDep,
    runtime: RuntimeDep,
) -> EnvVarRevealResponse:
    """Explicitly decrypt and reveal a single env var value (operator+, audited)."""
    await _require_bot(db, bot_id)
    row = (
        await db.execute(select(BotEnvVar).where(BotEnvVar.bot_id == bot_id, BotEnvVar.key == key))
    ).scalar_one_or_none()
    if row is None:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Environment variable {key!r} not found.",
            explanation="This bot has no stored variable with that key.",
            code="env_not_found",
        )
    plaintext = runtime.vault.decrypt(bot_id, row.key, row.encrypted_value)
    await append_audit_log(
        db,
        actor_id=user.id,
        actor_username=user.username,
        actor_role=user.role,
        action="bot.env_revealed",
        resource_type="bot_env",
        resource_id=bot_id,
        ip_address=client_ip_from_request(request),
        details={"key": row.key},
    )
    await db.commit()
    return EnvVarRevealResponse(key=row.key, value=plaintext)


@router.delete("/{bot_id}/env/{key}")
async def delete_bot_env(
    bot_id: str,
    key: str,
    request: Request,
    user: OperatorUserDep,
    db: DbDep,
) -> dict[str, str]:
    """Delete an encrypted environment variable from a bot."""
    await _require_bot(db, bot_id)
    row = (
        await db.execute(select(BotEnvVar).where(BotEnvVar.bot_id == bot_id, BotEnvVar.key == key))
    ).scalar_one_or_none()
    if row is None:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Environment variable {key!r} not found.",
            explanation="No variable with that key exists on this bot.",
            code="env_not_found",
        )
    await db.delete(row)
    await append_audit_log(
        db,
        actor_id=user.id,
        actor_username=user.username,
        actor_role=user.role,
        action="bot.env_deleted",
        resource_type="bot_env",
        resource_id=bot_id,
        ip_address=client_ip_from_request(request),
        details={"key": key},
    )
    await db.commit()
    return {"status": "deleted", "key": key}


# ---------------------------------------------------------------------------
# Logs, Search, Download, SSE & WebSocket Streaming
# ---------------------------------------------------------------------------


@router.get("/{bot_id}/logs", response_model=list[BotLogResponse])
async def get_bot_logs(
    bot_id: str,
    _user: ViewerUserDep,
    db: DbDep,
    q: Annotated[str | None, Query(max_length=200)] = None,
    stream: Annotated[str | None, Query(max_length=16)] = None,
    level: Annotated[str | None, Query(max_length=16)] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[BotLogResponse]:
    """Fetch searchable, filterable stdout/stderr/system log lines for a bot."""
    await _require_bot(db, bot_id)
    stmt = select(BotLog).where(BotLog.bot_id == bot_id)
    if stream:
        stmt = stmt.where(BotLog.stream == stream)
    if level:
        stmt = stmt.where(BotLog.level == level.upper())
    if q:
        stmt = stmt.where(BotLog.message.ilike(f"%{q}%"))
    stmt = stmt.order_by(BotLog.id.desc()).offset(offset).limit(limit)
    rows = list((await db.execute(stmt)).scalars().all())
    rows.reverse()
    return [BotLogResponse.model_validate(r) for r in rows]


@router.get("/{bot_id}/logs/download", response_class=PlainTextResponse)
async def download_bot_logs(
    bot_id: str,
    _user: ViewerUserDep,
    db: DbDep,
) -> PlainTextResponse:
    """Download complete bot logs as a plain-text file."""
    bot = await _require_bot(db, bot_id)
    rows = (
        await db.execute(select(BotLog).where(BotLog.bot_id == bot_id).order_by(BotLog.id.asc()))
    ).scalars().all()
    lines = [
        f"[{r.created_at.isoformat()}] [{r.stream.upper()}] [{r.level}] {r.message}"
        for r in rows
    ]
    safe_name = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in bot.name)
    return PlainTextResponse(
        content="\n".join(lines) + ("\n" if lines else ""),
        headers={"Content-Disposition": f'attachment; filename="{safe_name}-logs.txt"'},
    )


@router.get("/{bot_id}/logs/stream", response_class=EventSourceResponse)
async def stream_bot_logs_sse(
    bot_id: str,
    request: Request,
    _user: ViewerUserDep,
    db: DbDep,
    runtime: RuntimeDep,
    since_id: Annotated[int, Query(ge=0)] = 0,
) -> AsyncIterable[ServerSentEvent]:
    """Stream recent and real-time bot logs over Server-Sent Events (SSE)."""
    await _require_bot(db, bot_id)
    stmt = select(BotLog).where(BotLog.bot_id == bot_id)
    if since_id > 0:
        stmt = stmt.where(BotLog.id > since_id)
    stmt = stmt.order_by(BotLog.id.desc()).limit(50)
    tail = list((await db.execute(stmt)).scalars().all())
    tail.reverse()

    last_sent_id = since_id
    for r in tail:
        last_sent_id = max(last_sent_id, r.id)
        yield ServerSentEvent(
            event="log.line",
            id=str(r.id),
            data=BotLogResponse.model_validate(r).model_dump(mode="json"),
        )

    async with runtime.event_bus.subscribe(f"bot_logs:{bot_id}") as queue:
        while True:
            if await request.is_disconnected():
                break
            try:
                ev = await asyncio.wait_for(queue.get(), timeout=15.0)
                data: dict[str, Any] = ev.get("data", {})
                row_id = int(data.get("id") or 0)
                if row_id and row_id <= last_sent_id:
                    continue
                if row_id:
                    last_sent_id = row_id
                yield ServerSentEvent(
                    event=ev.get("event", "log.line"),
                    id=str(row_id) if row_id else None,
                    data=data,
                )
            except asyncio.TimeoutError:
                yield ServerSentEvent(comment="keepalive")


@ws_router.websocket("/ws/bots/{bot_id}/logs")
async def websocket_bot_logs(websocket: WebSocket, bot_id: str) -> None:
    """Real-time bidirectional WebSocket stream for a bot's stdout/stderr logs."""
    runtime = websocket.app.state.runtime
    claims = await authenticate_websocket(websocket, runtime)
    if claims is None:
        await websocket.close(code=4401)
        return

    await websocket.accept()
    from ..db import get_session_factory

    last_sent_id = 0
    try:
        session_factory = get_session_factory()
        async with session_factory() as session:
            bot = await session.get(Bot, bot_id)
            if bot is None:
                await websocket.send_json({"event": "error", "data": {"detail": "Bot not found"}})
                await websocket.close(code=4404)
                return
            rows = list(
                (
                    await session.execute(
                        select(BotLog)
                        .where(BotLog.bot_id == bot_id)
                        .order_by(BotLog.id.desc())
                        .limit(50)
                    )
                )
                .scalars()
                .all()
            )
            rows.reverse()
            for r in rows:
                last_sent_id = max(last_sent_id, r.id)
                await websocket.send_json(
                    {
                        "event": "log.line",
                        "data": BotLogResponse.model_validate(r).model_dump(mode="json"),
                    }
                )

        async with runtime.event_bus.subscribe(f"bot_logs:{bot_id}") as queue:
            while True:
                try:
                    ev = await asyncio.wait_for(queue.get(), timeout=15.0)
                    data = ev.get("data", {})
                    row_id = int(data.get("id") or 0)
                    if row_id and row_id <= last_sent_id:
                        continue
                    if row_id:
                        last_sent_id = row_id
                    await websocket.send_json(ev)
                except asyncio.TimeoutError:
                    await websocket.send_json({"event": "ping", "data": {}})
    except WebSocketDisconnect:
        return
    except Exception:
        with contextlib.suppress(Exception):
            await websocket.close()


# =============================================================================
# Per-Bot Access Control (Everyone vs. Allowlist vs. Owner Only) & Telegram 10.5
# =============================================================================


async def _find_telegram_token(
    db: AsyncSession, runtime: RuntimeDep, bot_id: str
) -> tuple[str | None, str | None]:
    """Look up an encrypted TELEGRAM_BOT_TOKEN (or BOT_TOKEN) in-memory without exposing it."""
    env_rows = (
        await db.execute(select(BotEnvVar).where(BotEnvVar.bot_id == bot_id))
    ).scalars().all()
    by_key = {row.key.upper(): row for row in env_rows}
    for candidate in ("TELEGRAM_BOT_TOKEN", "TG_BOT_TOKEN", "BOT_TOKEN"):
        row = by_key.get(candidate)
        if row is not None:
            return row.key, runtime.vault.decrypt(bot_id, row.key, row.encrypted_value)
    return None, None


@router.put("/{bot_id}/access", response_model=BotResponse)
async def update_bot_access_policy(
    bot_id: str,
    payload: BotAccessUpdateRequest,
    request: Request,
    user: OperatorUserDep,
    db: DbDep,
) -> BotResponse:
    """Configure who can use this hosted bot (everyone, specific allowlist, or owner only)."""
    from worker.telegram_sdk import parse_principal_list

    bot = await _require_bot(db, bot_id)
    allowed = list(parse_principal_list(payload.allowed_users))
    blocked = list(parse_principal_list(payload.blocked_users))

    if payload.access_mode in ("allowlist", "owner_only") and not allowed:
        raise ApiError(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Add at least one Telegram user ID, @username, or chat ID for restricted access.",
            explanation=(
                "Allowlist and Owner Only modes require at least one permitted user or chat identifier."
            ),
            code="access_allowlist_empty",
        )

    bot.access_mode = payload.access_mode
    bot.allowed_users = allowed
    bot.blocked_users = blocked
    bot.access_denied_message = payload.access_denied_message.strip()

    await append_audit_log(
        db,
        actor_id=user.id,
        actor_username=user.username,
        actor_role=user.role,
        action="bot.access_policy_updated",
        resource_type="bot",
        resource_id=bot.id,
        ip_address=client_ip_from_request(request),
        details={
            "access_mode": bot.access_mode,
            "allowed_count": len(allowed),
            "blocked_count": len(blocked),
        },
    )
    await db.commit()
    await db.refresh(bot)
    return await serialize_bot(db, bot)


@router.get("/{bot_id}/telegram/info", response_model=TelegramBotInfoResponse)
async def get_bot_telegram_info(
    bot_id: str,
    _user: ViewerUserDep,
    db: DbDep,
    runtime: RuntimeDep,
) -> TelegramBotInfoResponse:
    """Query Telegram Bot API 10.5 `getMe` (BotFullInfo) using the bot's vaulted token."""
    from worker.telegram_sdk import TelegramAPIError, TelegramBotAPI105Client

    await _require_bot(db, bot_id)
    env_key, token = await _find_telegram_token(db, runtime, bot_id)
    if not token:
        return TelegramBotInfoResponse(configured=False)

    try:
        client = TelegramBotAPI105Client(token)
        info = await client.get_me()
    except (ValueError, TelegramAPIError) as exc:
        return TelegramBotInfoResponse(
            configured=True,
            token_env_key=env_key,
            error=str(exc),
        )

    return TelegramBotInfoResponse(
        configured=True,
        token_env_key=env_key,
        bot_id=info.get("id"),
        first_name=info.get("first_name"),
        username=info.get("username"),
        active_usernames=list(info.get("active_usernames") or []),
        can_join_groups=info.get("can_join_groups"),
        can_read_all_group_messages=info.get("can_read_all_group_messages"),
        supports_inline_queries=info.get("supports_inline_queries"),
        inline_query_placeholder=info.get("inline_query_placeholder"),
        needs_inline_query_location=info.get("needs_inline_query_location"),
        has_topics_enabled=info.get("has_topics_enabled"),
        has_topic_sidebar=info.get("has_topic_sidebar"),
    )


@router.put("/{bot_id}/telegram/settings", response_model=TelegramBotInfoResponse)
async def update_bot_telegram_settings(
    bot_id: str,
    payload: TelegramBotSettingsUpdateRequest,
    request: Request,
    user: OperatorUserDep,
    db: DbDep,
    runtime: RuntimeDep,
) -> TelegramBotInfoResponse:
    """Update Telegram Bot API 10.5 bot settings via `setMySettings` directly from the UI."""
    from worker.telegram_sdk import TelegramAPIError, TelegramBotAPI105Client

    await _require_bot(db, bot_id)
    env_key, token = await _find_telegram_token(db, runtime, bot_id)
    if not token:
        raise ApiError(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No Telegram bot token found in Encrypted Env Vars.",
            explanation="Store TELEGRAM_BOT_TOKEN (or BOT_TOKEN) in the Encrypted Env Vars tab first.",
            code="telegram_token_missing",
        )

    try:
        client = TelegramBotAPI105Client(token)
        await client.set_my_settings(
            can_join_groups=payload.can_join_groups,
            can_read_all_group_messages=payload.can_read_all_group_messages,
            supports_inline_queries=payload.supports_inline_queries,
            has_topics_enabled=payload.has_topics_enabled,
            has_topic_sidebar=payload.has_topic_sidebar,
            callback_query_mode=payload.callback_query_mode,
        )
        info = await client.get_me()
    except (ValueError, TelegramAPIError) as exc:
        raise ApiError(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
            explanation="Telegram Bot API rejected or failed to apply setMySettings.",
            code="telegram_api_error",
        ) from exc

    await append_audit_log(
        db,
        actor_id=user.id,
        actor_username=user.username,
        actor_role=user.role,
        action="bot.telegram_settings_updated",
        resource_type="bot",
        resource_id=bot_id,
        ip_address=client_ip_from_request(request),
        details=payload.model_dump(exclude_none=True),
    )
    await db.commit()

    return TelegramBotInfoResponse(
        configured=True,
        token_env_key=env_key,
        bot_id=info.get("id"),
        first_name=info.get("first_name"),
        username=info.get("username"),
        active_usernames=list(info.get("active_usernames") or []),
        can_join_groups=info.get("can_join_groups"),
        can_read_all_group_messages=info.get("can_read_all_group_messages"),
        supports_inline_queries=info.get("supports_inline_queries"),
        inline_query_placeholder=info.get("inline_query_placeholder"),
        needs_inline_query_location=info.get("needs_inline_query_location"),
        has_topics_enabled=info.get("has_topics_enabled"),
        has_topic_sidebar=info.get("has_topic_sidebar"),
    )
