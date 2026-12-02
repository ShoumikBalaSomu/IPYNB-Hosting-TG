"""Immutable notebook version history, cell viewer, AST safety findings, and rollback routes."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, File, Form, Request, UploadFile, status
from sqlalchemy import func, select

from ..deps import DbDep, OperatorUserDep, RuntimeDep, ViewerUserDep, client_ip_from_request
from ..models import Bot, NotebookVersion
from ..schemas import NotebookCellView, NotebookVersionResponse
from ..security import (
    NotebookValidationError,
    resolve_jailed_path,
    scan_notebook,
    validate_notebook_bytes,
)
from ..services.audit_service import append_audit_log
from ..services.errors import ApiError, explain_error_text
from .bots import _read_upload_bounded, _require_bot

_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from worker.notebook_engine import (  # noqa: E402
    extract_notebook_cells,
    parse_notebook_cells_for_view,
    parse_requirements_packages,
)

router = APIRouter(prefix="/api/bots", tags=["notebooks"])


@router.get("/{bot_id}/versions", response_model=list[NotebookVersionResponse])
async def list_notebook_versions(
    bot_id: str,
    _user: ViewerUserDep,
    db: DbDep,
) -> list[NotebookVersionResponse]:
    """List immutable notebook revision history for a bot."""
    await _require_bot(db, bot_id)
    rows = (
        await db.execute(
            select(NotebookVersion)
            .where(NotebookVersion.bot_id == bot_id)
            .order_by(NotebookVersion.version_number.desc())
        )
    ).scalars().all()
    return [NotebookVersionResponse.model_validate(r) for r in rows]


@router.post(
    "/{bot_id}/versions",
    response_model=NotebookVersionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_notebook_version(
    bot_id: str,
    request: Request,
    user: OperatorUserDep,
    db: DbDep,
    runtime: RuntimeDep,
    file: Annotated[UploadFile, File()],
    commit_message: Annotated[str, Form()] = "Updated notebook version",
    requirements_file: Annotated[UploadFile | None, File()] = None,
) -> NotebookVersionResponse:
    """Upload a new immutable `.ipynb` version for an existing bot and promote it active."""
    bot = await _require_bot(db, bot_id)
    raw_bytes = await _read_upload_bounded(file, runtime.settings.max_upload_bytes)
    req_bytes = (
        await _read_upload_bounded(requirements_file, 256 * 1024)
        if requirements_file is not None
        else None
    )

    try:
        validated = validate_notebook_bytes(
            raw_bytes,
            filename=file.filename or "notebook.ipynb",
            max_bytes=runtime.settings.max_upload_bytes,
        )
    except NotebookValidationError as exc:
        raise ApiError(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
            explanation=explain_error_text(str(exc)),
            code="invalid_notebook",
        ) from exc

    max_ver = (
        await db.execute(
            select(func.coalesce(func.max(NotebookVersion.version_number), 0)).where(
                NotebookVersion.bot_id == bot.id
            )
        )
    ).scalar_one()
    next_ver = int(max_ver) + 1

    scan_report = scan_notebook(validated.notebook)
    cells_view = parse_notebook_cells_for_view(validated.notebook)
    detected_packages: list[str] = []
    try:
        extracted = extract_notebook_cells(validated.notebook)
        detected_packages.extend(extracted.pip_packages)
    except SyntaxError:
        pass
    if req_bytes:
        detected_packages.extend(
            parse_requirements_packages(req_bytes.decode("utf-8", errors="replace"))
        )
    detected_packages = list(dict.fromkeys(detected_packages))

    bot_ws = resolve_jailed_path(runtime.settings.workspaces_dir, bot.id)
    versions_dir = resolve_jailed_path(bot_ws, "versions")
    versions_dir.mkdir(parents=True, exist_ok=True)
    ver_path = resolve_jailed_path(versions_dir, f"v{next_ver}.ipynb")
    raw_json_str = json.dumps(validated.notebook)
    ver_path.write_text(raw_json_str, encoding="utf-8")

    if req_bytes:
        req_path = resolve_jailed_path(bot_ws, "requirements.txt")
        req_path.write_bytes(req_bytes)

    version = NotebookVersion(
        bot_id=bot.id,
        version_number=next_ver,
        filename=validated.filename,
        sha256=validated.sha256,
        size_bytes=validated.byte_size,
        cell_count=validated.cell_count,
        cells_json=cells_view,
        raw_ipynb_path=str(ver_path),
        raw_ipynb_json=raw_json_str,
        detected_packages=detected_packages,
        ast_findings=scan_report.to_dict().get("findings", []),
        ast_risk_level=(
            scan_report.highest_severity.value if scan_report.highest_severity else "none"
        ),
        created_by=user.id,
        commit_message=commit_message[:512],
    )
    db.add(version)
    await db.flush()
    bot.active_version_id = version.id

    await append_audit_log(
        db,
        actor_id=user.id,
        actor_username=user.username,
        actor_role=user.role,
        action="notebook.version_uploaded",
        resource_type="notebook_version",
        resource_id=version.id,
        ip_address=client_ip_from_request(request),
        details={"bot_id": bot.id, "version_number": next_ver, "filename": validated.filename},
    )
    await db.commit()
    await db.refresh(version)
    out = NotebookVersionResponse.model_validate(version)
    out.cells = [NotebookCellView.model_validate(c) for c in version.cells_json]
    return out


@router.get("/{bot_id}/versions/{version_id}", response_model=NotebookVersionResponse)
async def get_notebook_version(
    bot_id: str,
    version_id: str,
    _user: ViewerUserDep,
    db: DbDep,
) -> NotebookVersionResponse:
    """Return notebook version metadata, AST scan findings, and parsed cells for viewing."""
    await _require_bot(db, bot_id)
    version = await db.get(NotebookVersion, version_id)
    if version is None or version.bot_id != bot_id:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Notebook version not found.",
            explanation=f"No version {version_id!r} exists for bot {bot_id!r}.",
            code="version_not_found",
        )
    out = NotebookVersionResponse.model_validate(version)
    out.cells = [NotebookCellView.model_validate(c) for c in (version.cells_json or [])]
    return out


@router.post("/{bot_id}/versions/{version_id}/rollback", response_model=NotebookVersionResponse)
async def rollback_notebook_version(
    bot_id: str,
    version_id: str,
    request: Request,
    user: OperatorUserDep,
    db: DbDep,
    runtime: RuntimeDep,
) -> NotebookVersionResponse:
    """Roll back the active notebook version for a bot (and restart if currently running)."""
    bot = await _require_bot(db, bot_id)
    version = await db.get(NotebookVersion, version_id)
    if version is None or version.bot_id != bot_id:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Notebook version not found.",
            explanation=f"No version {version_id!r} exists for bot {bot_id!r}.",
            code="version_not_found",
        )

    was_running = bot.status in {"Online", "Starting", "Degraded/Restarting"}
    bot.active_version_id = version.id
    await append_audit_log(
        db,
        actor_id=user.id,
        actor_username=user.username,
        actor_role=user.role,
        action="notebook.version_rollback",
        resource_type="notebook_version",
        resource_id=version.id,
        ip_address=client_ip_from_request(request),
        details={"bot_id": bot.id, "target_version": version.version_number},
    )
    await db.commit()

    if was_running:
        await runtime.supervisor.restart_bot(bot.id)

    out = NotebookVersionResponse.model_validate(version)
    out.cells = [NotebookCellView.model_validate(c) for c in (version.cells_json or [])]
    return out
