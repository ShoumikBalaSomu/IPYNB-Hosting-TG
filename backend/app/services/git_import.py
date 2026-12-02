"""SSRF-guarded Git repository & raw notebook import service."""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from ..security import (
    SSRFError,
    sanitize_filename,
    validate_git_url,
    validate_http_redirect,
    validate_ssrf_url,
)

logger = logging.getLogger(__name__)

_SAFE_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/\-]{1,128}$")


class GitImportError(ValueError):
    """Raised when Git or URL notebook import fails validation or retrieval."""


def _validate_subpath(subpath: str) -> str:
    cleaned = subpath.strip().lstrip("/")
    if not cleaned:
        raise GitImportError("subpath cannot be empty when specified.")
    if ".." in cleaned.split("/") or "\\" in cleaned or "\x00" in cleaned:
        raise GitImportError("subpath contains disallowed traversal characters.")
    return cleaned


async def _fetch_raw_ipynb_http(
    url: str,
    *,
    allow_http: bool = False,
    max_bytes: int = 10 * 1024 * 1024,
    timeout_seconds: float = 15.0,
) -> tuple[str, bytes]:
    """Fetch a raw .ipynb URL directly with redirect-by-redirect SSRF validation."""
    current_url = url
    visited: set[str] = set()
    async with httpx.AsyncClient(timeout=timeout_seconds, follow_redirects=False) as client:
        for _ in range(5):
            validate_ssrf_url(current_url, allow_http=allow_http)
            if current_url in visited:
                raise GitImportError("Redirect loop detected while fetching notebook URL.")
            visited.add(current_url)

            resp = await client.get(current_url)
            if resp.is_redirect and "location" in resp.headers:
                validated_next = validate_http_redirect(
                    resp.headers["location"], base_url=current_url, allow_http=allow_http
                )
                current_url = validated_next.url
                continue

            if resp.status_code >= 400:
                raise GitImportError(
                    f"Remote server returned HTTP {resp.status_code} for {current_url}."
                )
            if len(resp.content) > max_bytes:
                raise GitImportError(f"Remote notebook exceeds {max_bytes} byte upload limit.")
            raw_name = Path(urlsplit(current_url).path).name or "imported_bot.ipynb"
            if not raw_name.lower().endswith(".ipynb"):
                raw_name = f"{raw_name}.ipynb"
            return sanitize_filename(raw_name), resp.content

    raise GitImportError("Too many HTTP redirects while importing notebook.")


async def import_notebook_from_git(
    git_url: str,
    *,
    branch: str | None = None,
    subpath: str | None = None,
    allow_http: bool = False,
    max_bytes: int = 10 * 1024 * 1024,
) -> tuple[str, bytes, bytes | None]:
    """
    Safely import an `.ipynb` notebook (and optional `requirements.txt`) from a Git repo
    or direct `.ipynb` HTTPS URL after strict SSRF validation.

    Returns `(filename, ipynb_bytes, requirements_bytes_or_None)`.
    """
    try:
        validated = validate_git_url(git_url, allow_http=allow_http)
    except SSRFError as exc:
        raise GitImportError(str(exc)) from exc

    parsed_path = urlsplit(validated.url).path
    if parsed_path.lower().endswith(".ipynb"):
        filename, ipynb_bytes = await _fetch_raw_ipynb_http(
            validated.url, allow_http=allow_http, max_bytes=max_bytes
        )
        return filename, ipynb_bytes, None

    if branch is not None and branch.strip():
        clean_branch = branch.strip()
        if not _SAFE_BRANCH_RE.match(clean_branch) or clean_branch.startswith("-"):
            raise GitImportError("Invalid Git branch name.")
    else:
        clean_branch = None

    clean_subpath = _validate_subpath(subpath) if subpath else None

    tmp_dir = Path(tempfile.mkdtemp(prefix="ipynb_git_import_"))
    try:
        clone_dir = tmp_dir / "repo"
        cmd = [
            "git",
            "-c",
            "protocol.file.allow=never",
            "-c",
            "core.symlinks=false",
            "-c",
            "credential.helper=",
            "-c",
            "http.followRedirects=false",
            "clone",
            "--depth",
            "1",
            "--no-tags",
        ]
        if clean_branch:
            cmd.extend(["--branch", clean_branch])
        cmd.extend(["--", validated.url, str(clone_dir)])

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={"PATH": "/usr/local/bin:/usr/bin:/bin", "GIT_TERMINAL_PROMPT": "0"},
        )
        try:
            _stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=30.0)
        except asyncio.TimeoutError as exc:
            proc.kill()
            await proc.wait()
            raise GitImportError("Git clone timed out after 30 seconds.") from exc

        if proc.returncode != 0:
            err_msg = stderr.decode("utf-8", errors="replace").strip()
            raise GitImportError(f"Git clone failed: {err_msg or 'unknown git error'}")

        repo_real = clone_dir.resolve()
        if clean_subpath:
            target = (repo_real / clean_subpath).resolve()
            if target != repo_real and not target.is_relative_to(repo_real):
                raise GitImportError("Requested subpath escapes cloned repository.")
            if not target.is_file():
                raise GitImportError(f"Notebook file {clean_subpath!r} not found in repository.")
        else:
            candidates = sorted(
                p for p in repo_real.rglob("*.ipynb") if ".ipynb_checkpoints" not in p.parts
            )
            if not candidates:
                raise GitImportError("No .ipynb notebook file found in cloned repository.")
            target = candidates[0]

        if target.stat().st_size > max_bytes:
            raise GitImportError(f"Notebook {target.name} exceeds {max_bytes} byte limit.")

        filename = sanitize_filename(target.name)
        ipynb_bytes = target.read_bytes()

        req_bytes: bytes | None = None
        for req_candidate in (target.parent / "requirements.txt", repo_real / "requirements.txt"):
            if req_candidate.is_file() and not req_candidate.is_symlink():
                if req_candidate.stat().st_size <= 256 * 1024:
                    req_bytes = req_candidate.read_bytes()
                    break

        return filename, ipynb_bytes, req_bytes
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
