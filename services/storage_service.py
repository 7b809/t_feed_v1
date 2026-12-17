"""Persist isolated instruments to a daily JSON snapshot."""
import json
import os
from datetime import datetime
from core.config import ISOLATED_STORAGE_FILE

def save_isolated_instruments(document: dict) -> str:
    path = ISOLATED_STORAGE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(document, handle, ensure_ascii=False, indent=2, default=lambda value: value.isoformat() if isinstance(value, datetime) else str(value))
        handle.write("\n")
    os.replace(temporary, path)
    return str(path)
