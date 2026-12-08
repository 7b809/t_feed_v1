"""Sanitize filesystem paths from JSON responses exposed to clients.

Absolute paths remain available to application code and server-side logs. This
module only creates safe copies of response payloads before they are returned
over HTTP.
"""
from __future__ import annotations

import re
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any


_PATH_KEYS = {
    "path", "filepath", "file_path", "absolute_path", "file_location",
    "location_path", "directory", "directory_path", "dir", "dir_path",
    "root", "root_path", "project_root", "cwd", "working_directory",
    "source", "staging", "log_dir", "logs_dir", "data_dir", "backup_dir",
}

_WINDOWS_ABSOLUTE_PATH = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\)")
_UNIX_ABSOLUTE_PATH = re.compile(
    r"(?<![A-Za-z0-9:])"
    r"/(?:home|root|tmp|var|opt|srv|mnt|workspace|app|usr|etc|Users|Volumes|"
    r"private|data|code|project|projects|run)/"
    r"[^\s\"'<>),;]+"
)
_WINDOWS_PATH_IN_TEXT = re.compile(
    r"(?<![A-Za-z0-9])"
    r"(?:[A-Za-z]:[\\/]|\\\\[^/\\\s]+[\\/])"
    r"[^\s\"'<>),;]+"
)


def _is_url(value: str) -> bool:
    return "://" in value


def _is_filesystem_path(value: str, *, allow_relative: bool = False) -> bool:
    candidate = value.strip()
    if not candidate or _is_url(candidate):
        return False
    if _WINDOWS_ABSOLUTE_PATH.match(candidate):
        return True
    if candidate.startswith("/") and not candidate.startswith("//"):
        if candidate.startswith(("/api/", "/docs", "/redoc", "/openapi.json", "/static/")):
            return False
        return True
    if allow_relative and ("/" in candidate or "\\" in candidate):
        return True
    return False


def _basename(value: str) -> str:
    candidate = value.strip().rstrip("/\\")
    if not candidate:
        return ""
    if _WINDOWS_ABSOLUTE_PATH.match(candidate):
        return PureWindowsPath(candidate).name
    return PurePosixPath(candidate.replace("\\", "/")).name


def _is_path_key(normalized: str) -> bool:
    return (
        normalized in _PATH_KEYS
        or normalized.endswith(("_path", "_filepath", "_directory", "_dir"))
    )


def _safe_key(key: str) -> str:
    normalized = key.lower().replace("-", "_")
    if normalized in {
        "directory", "directory_path", "dir", "dir_path",
        "root", "root_path", "project_root",
    } or normalized.endswith(("_directory", "_dir", "_root_path")):
        return "directory_name"
    if normalized in {
        "path", "filepath", "file_path", "absolute_path",
        "file_location", "location_path",
    } or normalized.endswith(("_file_path", "_filepath", "_path")):
        return "file_name"
    if normalized in {"cwd", "working_directory"}:
        return "working_directory_name"
    return key


def _replace_path_match(match: re.Match[str]) -> str:
    raw = match.group(0)
    path = raw.rstrip(".,:!?")
    suffix = raw[len(path):]
    name = _basename(path)
    return f"<server-path>/{name}{suffix}" if name else f"<server-path>{suffix}"


def _sanitize_string(value: str) -> str:
    value = _UNIX_ABSOLUTE_PATH.sub(_replace_path_match, value)
    value = _WINDOWS_PATH_IN_TEXT.sub(_replace_path_match, value)
    return value


def sanitize_public_payload(value: Any) -> Any:
    """Recursively remove absolute filesystem locations from public payloads.

    Path-bearing keys are converted to safe names (for example, path becomes
    file_name). Absolute paths embedded in error messages or other string
    values are replaced with <server-path>/<basename>. The input is not mutated.
    """
    if isinstance(value, list):
        return [sanitize_public_payload(item) for item in value]

    if isinstance(value, tuple):
        return [sanitize_public_payload(item) for item in value]

    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for raw_key, item in value.items():
            key = str(raw_key)
            normalized = key.lower().replace("-", "_")
            if isinstance(item, str) and _is_path_key(normalized):
                if _is_filesystem_path(
                    item,
                    allow_relative=(
                        normalized.endswith(("_path", "_filepath"))
                        or normalized in {"path", "filepath", "file_path"}
                    ),
                ):
                    safe_key = _safe_key(key)
                    safe_value = _basename(item)
                    sanitized[safe_key] = safe_value or "<redacted>"
                    continue

            sanitized[key] = sanitize_public_payload(item)
        return sanitized

    if isinstance(value, str):
        return _sanitize_string(value)

    return value
