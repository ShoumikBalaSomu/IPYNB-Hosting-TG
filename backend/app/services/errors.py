"""Plain-English error translation and structured API error helpers."""

from __future__ import annotations

import traceback as tb_module
from dataclasses import dataclass


@dataclass
class ApiError(Exception):
    """Domain exception serialized as `{detail, explanation, traceback, code}`."""

    status_code: int
    detail: str
    explanation: str
    code: str = "api_error"
    tb: str | None = None


def explain_error_text(detail: str, exit_code: int | None = None) -> str:
    """Return a concise, plain-English explanation for common runtime/API failures."""
    text = (detail or "").lower()

    if exit_code == 137 or "memoryerror" in text or "oom" in text:
        return (
            "The bot process was terminated because it exceeded memory limits or received SIGKILL "
            "(exit code 137). Increase the bot's RAM limit or reduce in-memory allocations."
        )
    if exit_code in (143, -15) or "sigterm" in text:
        return "The bot process stopped cleanly after receiving a graceful SIGTERM shutdown signal."
    if exit_code in (139, -11):
        return "A native extension inside the bot crashed with a segmentation fault (exit code 139)."
    if "zerodivisionerror" in text:
        return (
            "Your notebook code attempted to divide by zero. Guard the denominator check before "
            "performing division."
        )
    if "modulenotfounderror" in text or "importerror" in text:
        return (
            "A required Python package is missing from this bot's isolated virtual environment. "
            "Add `%pip install <package>` at the top of your notebook or include a requirements file."
        )
    if "syntaxerror" in text or "indentationerror" in text:
        return (
            "One of the notebook code cells contains invalid Python syntax or inconsistent "
            "indentation. Inspect the cell source in the Notebook Cells drawer."
        )
    if "ssrf" in text or "private" in text or "loopback" in text or "metadata" in text:
        return (
            "The supplied URL resolved to a private, loopback, or cloud-metadata network address "
            "and was blocked to prevent Server-Side Request Forgery (SSRF)."
        )
    if "csrf" in text:
        return (
            "The Cross-Site Request Forgery (CSRF) security header did not match your session "
            "cookie. Refresh the page and retry the action."
        )
    if "totp" in text or "2fa" in text:
        return "The 6-digit authenticator code was missing, expired, or incorrect."
    if "rate limit" in text or "too many requests" in text:
        return "Too many requests were sent in a short window. Wait a few seconds and try again."
    if "nbformat" in text or "jsondecodeerror" in text or "valid notebook" in text:
        return (
            "The uploaded file is not a valid Jupyter Notebook (.ipynb) JSON document conforming to "
            "nbformat v4/v5."
        )
    if "path traversal" in text or "invalid filename" in text:
        return "The filename contained unsafe path characters (`..`, slashes, or reserved names)."
    if "timeout" in text or "timed out" in text:
        return "The operation exceeded its time limit before completing."
    if exit_code is not None and exit_code != 0:
        return (
            f"The bot exited unexpectedly with non-zero exit code {exit_code}. Check the live "
            "console stderr output around the crash timestamp."
        )
    return (
        "An unexpected server or runtime error occurred. Review the technical detail and "
        "traceback below for diagnostic context."
    )


def format_traceback(exc: BaseException | None = None) -> str | None:
    """Format an exception traceback safely without leaking environment secrets."""
    if exc is not None:
        return "".join(tb_module.format_exception(type(exc), exc, exc.__traceback__))
    return None
