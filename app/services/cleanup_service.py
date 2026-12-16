"""Safe, best-effort cleanup for explicitly configured temporary directories."""
from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import Any

from app.config import PROJECT_ROOT

logger = logging.getLogger(__name__)


def _protected_paths(config: Any) -> tuple[Path, ...]:
    """Persistent/runtime locations that must never be removed by CLEANUP_DIRS."""
    candidates = (
        PROJECT_ROOT / ".git",
        PROJECT_ROOT / ".github",
        PROJECT_ROOT / "app",
        PROJECT_ROOT / "tests",
        PROJECT_ROOT / "templates",
        PROJECT_ROOT / "docs",
        PROJECT_ROOT / ".venv",
        PROJECT_ROOT / "venv",
        PROJECT_ROOT / "myenv",
        config.logs_path,
        config.instruments_file,
        config.pivot_levels_path,
        config.supertrend_state_path,
        config.xm_tradeedgepro_state_path,
    )
    return tuple(Path(path).resolve() for path in candidates)


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _validate_cleanup_target(path: Path, protected: tuple[Path, ...]) -> None:
    root = PROJECT_ROOT.resolve()
    target = path.resolve(strict=False)

    if target == root or not _is_within(target, root):
        raise ValueError(f"cleanup path must be a child of project root: {path}")

    # Do not follow symlinks from a configured path, even when they point back
    # inside the repository. This avoids deleting an unintended target.
    raw = Path(path)
    probe = raw if raw.is_absolute() else root / raw
    try:
        relative = probe.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"cleanup path is outside project root: {path}") from exc

    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"cleanup path contains a symbolic link: {current}")

    for keep in protected:
        # Reject protected folders, their descendants, and any parent that
        # would contain a protected folder (for example data/).
        if _is_within(target, keep) or _is_within(keep, target):
            raise ValueError(f"cleanup path overlaps protected path: {keep}")


def cleanup_configured_dirs(config: Any, *, phase: str) -> None:
    """Remove configured temporary directories, isolating errors per entry.

    Failures are logged but do not prevent application startup or shutdown.
    """
    try:
        targets = config.cleanup_dirs_list
        protected = _protected_paths(config)
    except Exception:
        logger.exception("Unable to resolve CLEANUP_DIRS during %s cleanup", phase)
        return

    if not targets:
        logger.info("CLEANUP_DIRS is empty; no %s cleanup required", phase)
        return

    for configured_path in targets:
        try:
            target = Path(configured_path)
            _validate_cleanup_target(target, protected)
            if not target.exists():
                logger.info("Cleanup skipped; directory does not exist phase=%s path=%s",
                            phase, target)
                continue
            if not target.is_dir():
                raise ValueError(f"cleanup target is not a directory: {target}")
            shutil.rmtree(target)
            logger.info("Cleanup completed phase=%s path=%s", phase, target)
        except Exception:
            logger.exception("Cleanup failed phase=%s path=%s; continuing",
                             phase, configured_path)
