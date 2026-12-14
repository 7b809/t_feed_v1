"""Regression tests for the merged application log."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def test_fastapp_project_log_merges_all_records_without_cycle_throttling(tmp_path):
    script = r"""
import logging
import sys
from pathlib import Path
from app.logging_config import configure_logging

log_dir = Path(sys.argv[1])
configure_logging(log_dir, cycle_log_every=100)

ema = logging.getLogger("app.services.ema_feed_service")
trade = logging.getLogger("app.services.xm_tradeedgepro_feed_service")
ema.info("cycle one complete", extra={"cycle_complete": True, "cycle_number": 1})
trade.warning("option contract lookup failed")
ema.info("cycle two complete", extra={"cycle_complete": True, "cycle_number": 2})
"""
    subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        check=True,
        capture_output=True,
        text=True,
    )

    combined_log = tmp_path / "fastapp_project.log"
    assert combined_log.is_file()

    lines = combined_log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3
    assert "cycle one complete" in lines[0]
    assert "option contract lookup failed" in lines[1]
    assert "cycle two complete" in lines[2]


def test_fastapp_project_log_redacts_telegram_bot_tokens(tmp_path):
    token = "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi"
    script = r"""
import logging
import sys
from pathlib import Path
from app.logging_config import configure_logging

configure_logging(Path(sys.argv[1]))
logging.getLogger("app.test").error("request failed token=%s", sys.argv[2])
"""
    subprocess.run(
        [sys.executable, "-c", script, str(tmp_path), token],
        check=True,
        capture_output=True,
        text=True,
    )

    contents = (tmp_path / "fastapp_project.log").read_text(encoding="utf-8")
    assert token not in contents
    assert "<REDACTED>" in contents
