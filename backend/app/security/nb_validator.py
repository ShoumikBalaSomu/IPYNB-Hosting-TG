"""Strict .ipynb upload size, JSON depth, nbformat v4/v5 schema, and filename sanitization."""

from __future__ import annotations

import hashlib
import json
from pathlib import PurePosixPath
import re
from typing import Any
import warnings

import nbformat
from nbformat import NBFormatError
from pydantic import BaseModel, Field

DEFAULT_MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MiB
DEFAULT_MAX_CELLS = 500
DEFAULT_MAX_JSON_DEPTH = 32
DEFAULT_MAX_CELL_SOURCE_BYTES = 512 * 1024

_WINDOWS_RESERVED_STEMS = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_SAFE_CHAR_RE = re.compile(r"[^A-Za-z0-9._-]+")
_ALLOWED_CELL_TYPES = frozenset({"code", "markdown", "raw"})


class NotebookValidationError(ValueError):
    """Raised when an uploaded or imported .ipynb fails security or schema validation."""


class FilenameValidationError(NotebookValidationError):
    """Raised when a filename contains traversal sequences, null bytes, or reserved names."""


class ValidatedNotebook(BaseModel):
    """Normalized metadata and validated payload for an accepted .ipynb file."""

    filename: str
    nbformat: int
    nbformat_minor: int
    cell_count: int
    code_cell_count: int
    markdown_cell_count: int
    byte_size: int
    sha256: str
    notebook: dict[str, Any]
    warnings: list[str] = Field(default_factory=list)


def sanitize_filename(
    filename: str,
    *,
    allowed_extensions: tuple[str, ...] = (".ipynb",),
    max_length: int = 128,
) -> str:
    """Validate and sanitize a notebook filename while strictly blocking path traversal."""
    if not isinstance(filename, str):
        raise FilenameValidationError("Filename must be a string.")
    if "\x00" in filename:
        raise FilenameValidationError("Filename contains null bytes.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in filename):
        raise FilenameValidationError("Filename contains control characters.")

    stripped = filename.strip()
    if not stripped:
        raise FilenameValidationError("Filename cannot be empty.")
    if "/" in stripped or "\\" in stripped or ".." in stripped:
        raise FilenameValidationError("Filename contains disallowed path separator or traversal sequence.")
    if stripped.startswith("."):
        raise FilenameValidationError("Hidden dotfiles and relative dot names are not permitted.")

    posix_name = PurePosixPath(stripped).name
    if posix_name != stripped:
        raise FilenameValidationError("Filename must be a plain basename without directory components.")

    stem_root = posix_name.split(".", 1)[0].upper()
    if stem_root in _WINDOWS_RESERVED_STEMS:
        raise FilenameValidationError(f"Filename uses reserved device name {stem_root!r}.")

    normalized = _SAFE_CHAR_RE.sub("_", posix_name).strip("._")
    if not normalized or ".." in normalized:
        raise FilenameValidationError("Filename contains no valid safe characters.")

    lowered = normalized.lower()
    if allowed_extensions and not any(lowered.endswith(ext.lower()) for ext in allowed_extensions):
        raise FilenameValidationError(
            f"Filename must end with one of {', '.join(allowed_extensions)}."
        )

    if len(normalized) > max_length:
        raise FilenameValidationError(f"Filename exceeds maximum length of {max_length} characters.")

    return normalized


def check_json_depth(raw_text: str, *, max_depth: int = DEFAULT_MAX_JSON_DEPTH) -> int:
    """Iteratively inspect JSON object/array nesting depth without risking RecursionError."""
    if max_depth < 1:
        raise ValueError("max_depth must be >= 1.")

    depth = 0
    observed_max = 0
    in_string = False
    escaped = False

    for ch in raw_text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue

        if ch == '"':
            in_string = True
        elif ch in "{[":
            depth += 1
            if depth > observed_max:
                observed_max = depth
            if depth > max_depth:
                raise NotebookValidationError(
                    f"JSON nesting depth {depth} exceeds maximum permitted depth of {max_depth}."
                )
        elif ch in "}]":
            depth -= 1
            if depth < 0:
                raise NotebookValidationError("Malformed JSON: unmatched closing bracket.")

    return observed_max


def _cell_source_size(source: Any) -> int:
    if isinstance(source, str):
        return len(source.encode("utf-8"))
    if isinstance(source, list) and all(isinstance(line, str) for line in source):
        return sum(len(line.encode("utf-8")) for line in source)
    raise NotebookValidationError("Cell 'source' must be a string or list of strings.")


def _validate_v5_structure(data: dict[str, Any]) -> None:
    """Validate nbformat 5 structure explicitly (nbformat package currently bundles up to v4)."""
    if not isinstance(data.get("metadata"), dict):
        raise NotebookValidationError("Notebook 'metadata' must be a JSON object.")
    cells = data.get("cells")
    if not isinstance(cells, list):
        raise NotebookValidationError("Notebook 'cells' must be a JSON array.")

    for idx, cell in enumerate(cells):
        if not isinstance(cell, dict):
            raise NotebookValidationError(f"Cell {idx} must be a JSON object.")
        cell_type = cell.get("cell_type")
        if cell_type not in _ALLOWED_CELL_TYPES:
            raise NotebookValidationError(f"Cell {idx} has unsupported cell_type {cell_type!r}.")
        if not isinstance(cell.get("metadata"), dict):
            raise NotebookValidationError(f"Cell {idx} 'metadata' must be a JSON object.")
        _cell_source_size(cell.get("source"))
        if cell_type == "code":
            outputs = cell.get("outputs", [])
            if not isinstance(outputs, list):
                raise NotebookValidationError(f"Code cell {idx} 'outputs' must be a JSON array.")
            exec_count = cell.get("execution_count")
            if exec_count is not None and (isinstance(exec_count, bool) or not isinstance(exec_count, int)):
                raise NotebookValidationError(f"Code cell {idx} 'execution_count' must be int or null.")


def _find_suspicious_keys(obj: Any) -> list[str]:
    hits: list[str] = []
    stack = [obj]
    forbidden = {"__proto__", "constructor", "prototype"}
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            for key, value in current.items():
                if key in forbidden:
                    hits.append(str(key))
                if isinstance(value, (dict, list)):
                    stack.append(value)
        elif isinstance(current, list):
            for item in current:
                if isinstance(item, (dict, list)):
                    stack.append(item)
    return sorted(set(hits))


def validate_notebook_bytes(
    raw_bytes: bytes,
    *,
    filename: str | None = None,
    max_bytes: int = DEFAULT_MAX_UPLOAD_BYTES,
    max_cells: int = DEFAULT_MAX_CELLS,
    max_json_depth: int = DEFAULT_MAX_JSON_DEPTH,
    max_cell_source_bytes: int = DEFAULT_MAX_CELL_SOURCE_BYTES,
) -> ValidatedNotebook:
    """Strictly validate uploaded .ipynb bytes against size, JSON depth, and nbformat v4/v5 rules."""
    if not isinstance(raw_bytes, (bytes, bytearray)):
        raise NotebookValidationError("Notebook payload must be bytes.")
    raw = bytes(raw_bytes)
    if len(raw) == 0:
        raise NotebookValidationError("Notebook payload is empty.")
    if len(raw) > max_bytes:
        raise NotebookValidationError(
            f"Notebook size {len(raw)} bytes exceeds maximum limit of {max_bytes} bytes."
        )

    safe_name = sanitize_filename(filename) if filename is not None else "notebook.ipynb"
    digest = hashlib.sha256(raw).hexdigest()

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise NotebookValidationError("Notebook file must be valid UTF-8 encoded JSON.") from exc

    check_json_depth(text, max_depth=max_json_depth)

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise NotebookValidationError(f"Invalid JSON syntax in notebook: {exc.msg}") from exc

    if not isinstance(parsed, dict):
        raise NotebookValidationError("Notebook top-level JSON value must be an object.")

    major = parsed.get("nbformat")
    minor = parsed.get("nbformat_minor")
    if isinstance(major, bool) or major not in (4, 5):
        raise NotebookValidationError(f"Unsupported nbformat version {major!r}; only v4 and v5 are accepted.")
    if isinstance(minor, bool) or not isinstance(minor, int) or minor < 0:
        raise NotebookValidationError("nbformat_minor must be a non-negative integer.")

    cells = parsed.get("cells")
    if not isinstance(cells, list):
        raise NotebookValidationError("Notebook must contain a 'cells' list.")
    if len(cells) > max_cells:
        raise NotebookValidationError(f"Notebook contains {len(cells)} cells, exceeding cap of {max_cells}.")

    code_count = 0
    md_count = 0
    for idx, cell in enumerate(cells):
        if not isinstance(cell, dict):
            raise NotebookValidationError(f"Cell {idx} must be a JSON object.")
        size_bytes = _cell_source_size(cell.get("source", ""))
        if size_bytes > max_cell_source_bytes:
            raise NotebookValidationError(
                f"Cell {idx} source ({size_bytes} bytes) exceeds cap of {max_cell_source_bytes} bytes."
            )
        ctype = cell.get("cell_type")
        if ctype == "code":
            code_count += 1
        elif ctype == "markdown":
            md_count += 1

    validation_warnings: list[str] = []
    suspicious = _find_suspicious_keys(parsed)
    if suspicious:
        raise NotebookValidationError(
            f"Notebook contains disallowed prototype-like keys: {', '.join(suspicious)}."
        )

    if major == 4:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            try:
                nb_node = nbformat.from_dict(parsed)
                nbformat.validate(nb_node)
            except (NBFormatError, ValueError, TypeError) as exc:
                raise NotebookValidationError(f"nbformat v4 schema validation failed: {exc}") from exc
            for item in caught:
                validation_warnings.append(str(item.message))
        normalized_dict = json.loads(nbformat.writes(nb_node))
    else:
        _validate_v5_structure(parsed)
        normalized_dict = parsed

    return ValidatedNotebook(
        filename=safe_name,
        nbformat=major,
        nbformat_minor=minor,
        cell_count=len(cells),
        code_cell_count=code_count,
        markdown_cell_count=md_count,
        byte_size=len(raw),
        sha256=digest,
        notebook=normalized_dict,
        warnings=validation_warnings,
    )
