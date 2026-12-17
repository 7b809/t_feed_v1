"""Startup data reset and cleanup for configured temporary directories.

Every path handled by this module is expressed **relative to PROJECT_ROOT**.
Absolute paths coming from configuration are converted to project-relative
form at the boundary; anything that resolves outside the project root is
rejected. Log messages always print the project-relative form.
"""
from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path
from typing import Any

from app.config import PROJECT_ROOT

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _remove_child(child: Path) -> None:
    """Remove a single filesystem entry without ever following symlinks.

    * Symlinks (to files, dirs, or broken) are unlinked.
    * Regular files / special files (FIFOs, sockets) are unlinked.
    * Directories are removed recursively via ``shutil.rmtree``.
    """
    if child.is_symlink():
        child.unlink()
    elif child.is_dir():
        shutil.rmtree(child)
    else:
        child.unlink()


def _is_within(path: Path, parent: Path) -> bool:
    """Return True if *path* is *parent* or a descendant of *parent*."""
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _to_project_relative(path: Path, root: Path) -> Path:
    """Normalize *path* to a project-relative ``Path``.

    Accepts either a project-relative or an absolute path. ``.`` and ``..``
    are normalized **without** resolving symlinks (so a symlinked path can
    still be detected and rejected later). Raises ``ValueError`` if the
    normalized location escapes the project root.
    """
    raw = Path(path)
    candidate = raw if raw.is_absolute() else root / raw
    normalized = Path(os.path.abspath(candidate))
    try:
        return normalized.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"path is outside project root: {path}") from exc


# ---------------------------------------------------------------------------
# Mandatory data/ cleanup
# ---------------------------------------------------------------------------

def clear_data_directory(*, phase: str) -> None:
    """Empty the project's ``data/`` directory without deleting the directory itself.

    This destructive reset is intended for application startup only. Shutdown
    must preserve generated indicator, instrument-master and option-chain data. The ``data/`` root and
    every child are handled explicitly:

    * If ``data/`` itself is a symlink, it is **unlinked**, never followed.
    * Symlinked children are unlinked rather than followed.
    * Errors on one child do not stop cleanup of the rest.
    """
    root = PROJECT_ROOT.resolve()
    data_root = root / "data"

    # Guard the data root itself before we touch anything inside it.
    if data_root.is_symlink():
        logger.warning(
            "Mandatory data/ cleanup: data/ is a symbolic link; unlinking instead "
            "of following phase=%s link=%s",
            phase, os.readlink(data_root),
        )
        data_root.unlink()
    elif data_root.exists() and not data_root.is_dir():
        logger.warning(
            "Mandatory data/ cleanup: data/ exists but is not a directory; "
            "removing phase=%s path=data/",
            phase,
        )
        data_root.unlink()

    # Recreate the directory so downstream services always find it present.
    data_root.mkdir(parents=True, exist_ok=True)

    removed = 0
    failed = 0
    for child in list(data_root.iterdir()):
        try:
            _remove_child(child)
            removed += 1
        except Exception:
            failed += 1
            logger.exception(
                "Mandatory data/ cleanup: failed to remove entry "
                "phase=%s path=data/%s",
                phase, child.name,
            )

    logger.info(
        "Mandatory data/ cleanup completed phase=%s removed=%d failed=%d",
        phase, removed, failed,
    )


# ---------------------------------------------------------------------------
# Configured CLEANUP_DIRS — project-relative
# ---------------------------------------------------------------------------

def _protected_relative_paths(config: Any) -> tuple[Path, ...]:
    """Protected locations, all expressed relative to PROJECT_ROOT."""
    root = PROJECT_ROOT.resolve()
    candidates: list[Path] = [
        Path(".git"),
        Path(".github"),
        Path("app"),
        Path("tests"),
        Path("templates"),
        Path("docs"),
        Path(".venv"),
        Path("venv"),
        Path("myenv"),
    ]
    for absolute in (
        config.logs_path,
        config.instruments_file,
        config.pivot_levels_path,
        config.supertrend_state_path,
        config.xm_tradeedgepro_state_path,
    ):
        candidates.append(_to_project_relative(Path(absolute), root))
    return tuple(candidates)


def _validate_relative_target(relative: Path, protected: tuple[Path, ...]) -> Path:
    """Validate a project-relative cleanup path and return its absolute form.

    Raises ``ValueError`` when:

    * the relative path is the project root itself (or empty);
    * it contains ``..``;
    * any segment is a symbolic link;
    * it overlaps (equal, ancestor, or descendant) a protected path.
    """
    if relative == Path(".") or not relative.parts:
        raise ValueError("cleanup path must be a child of project root, not the root itself")
    if any(part == ".." for part in relative.parts):
        raise ValueError(f"cleanup path must not contain '..': {relative}")

    root = PROJECT_ROOT.resolve()

    # Reject symlinks at any segment (without following them).
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(
                f"cleanup path contains a symbolic link: {relative} "
                f"(segment {part})"
            )

    for keep in protected:
        if _is_within(relative, keep) or _is_within(keep, relative):
            raise ValueError(f"cleanup path overlaps protected path: {keep}")

    return root / relative


def cleanup_configured_dirs(config: Any, *, phase: str) -> None:
    """Remove configured temporary directories, isolating errors per entry.

    All configured paths are treated as project-relative. Absolute paths from
    the instance are converted first; anything that resolves outside
    PROJECT_ROOT is rejected. The ``data/`` directory is managed by
    :func:`clear_data_directory` and skipped here, regardless of how it was
    configured (``data``, ``./data``, ``data/``, ``$ROOT/data``).
    """
    root = PROJECT_ROOT.resolve()

    try:
        targets = config.cleanup_dirs_list
        protected = _protected_relative_paths(config)
    except Exception:
        logger.exception(
            "Unable to resolve CLEANUP_DIRS during %s cleanup", phase
        )
        return

    if not targets:
        logger.info(
            "CLEANUP_DIRS is empty; no additional %s cleanup required", phase
        )
        return

    for configured_path in targets:
        # First step: normalize to project-relative. Anything outside the
        # project root is rejected here — never logged as an instance path.
        try:
            relative = _to_project_relative(Path(configured_path), root)
        except Exception:
            logger.exception(
                "Cleanup failed phase=%s path=%s; cannot resolve to "
                "project-relative path, continuing",
                phase, configured_path,
            )
            continue

        try:
            # Skip data/ regardless of how it was configured.
            if relative == Path("data"):
                logger.info(
                    "Cleanup target skipped phase=%s path=%s; data/ is "
                    "handled by mandatory lifecycle cleanup",
                    phase, relative,
                )
                continue

            absolute = _validate_relative_target(relative, protected)

            if not absolute.exists():
                logger.info(
                    "Cleanup skipped; directory does not exist "
                    "phase=%s path=%s",
                    phase, relative,
                )
                continue

            # Defense in depth: re-check just before deletion.
            if absolute.is_symlink():
                raise ValueError(
                    f"cleanup target became a symbolic link: {relative}"
                )
            if not absolute.is_dir():
                raise ValueError(
                    f"cleanup target is not a directory: {relative}"
                )

            shutil.rmtree(absolute)
            logger.info(
                "Cleanup completed phase=%s path=%s", phase, relative
            )

        except Exception:
            logger.exception(
                "Cleanup failed phase=%s path=%s; continuing",
                phase, relative,
            )