"""One-time, non-destructive migration of legacy indicator JSON into data/."""
from __future__ import annotations
import logging
import shutil
from pathlib import Path

logger = logging.getLogger(__name__)

def migrate_legacy_state_data(legacy_root: Path, pivot_levels_dir: Path, supertrend_dir: Path) -> dict[str, int]:
    legacy_root = Path(legacy_root)
    copied = {"pivot_levels": 0, "supertrend": 0, "skipped_newer": 0}
    if not legacy_root.exists():
        return copied
    for source in legacy_root.rglob("*.json"):
        if not source.is_file():
            continue
        name = source.name.lower()
        parts = list(source.relative_to(legacy_root).parts)
        if parts and parts[0].lower() in {"mega", "ema"}:
            parts = parts[1:]
        lowered = [part.lower() for part in parts]
        if "index" in lowered:
            idx = lowered.index("index")
            relative = Path(*parts[idx:])
        else:
            relative = Path(*parts) if parts else Path(source.name)
        if name == "levels.json":
            lower_rel = [part.lower() for part in relative.parts]
            if "index" in lower_rel:
                idx = lower_rel.index("index")
                folder = relative.parts[idx + 1] if idx + 1 < len(relative.parts) else "index"
            else:
                folder = relative.parent.name or "index"
            destination = Path(pivot_levels_dir) / "index" / folder / "levels.json"
            category = "pivot_levels"
        elif name.startswith("supertrend") and name.endswith(".json"):
            destination = Path(supertrend_dir) / relative
            category = "supertrend"
        else:
            continue
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.exists() and destination.stat().st_mtime_ns >= source.stat().st_mtime_ns:
                copied["skipped_newer"] += 1
                continue
            temporary = destination.with_name(destination.name + ".migration.tmp")
            shutil.copy2(source, temporary)
            temporary.replace(destination)
            copied[category] += 1
            logger.info("Migrated legacy state source=%s destination=%s", source, destination)
        except OSError:
            logger.exception("Could not migrate legacy state file %s", source)
    logger.info("Legacy state migration complete pivot_levels=%d supertrend=%d skipped_newer=%d legacy_backup_retained=%s",
                copied["pivot_levels"], copied["supertrend"], copied["skipped_newer"], legacy_root)
    return copied
