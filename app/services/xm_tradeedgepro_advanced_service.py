"""Advanced option-chain generation for the XM-TradeEdgePro batch API.

The option universe and Greeks are sourced from the existing algoai CLI.
This module deliberately does not reimplement instrument-master or option-Greek
logic; it validates and normalizes the CLI JSON output only.
"""
from __future__ import annotations

import asyncio
import json
import logging
import shlex
import subprocess
from datetime import date, datetime, time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app.config import Settings
from app.services.instrument_store import InstrumentStore

logger = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")
EXPIRY_ROLLOVER_TIME = time(16, 0)

_INDEX_ALIASES = {
    "NIFTY": "NIFTY",
    "NIFTY 50": "NIFTY",
    "BANKNIFTY": "BANKNIFTY",
    "NIFTY BANK": "BANKNIFTY",
    "MIDCPNIFTY": "MIDCPNIFTY",
    "NIFTY MID SELECT": "MIDCPNIFTY",
    "SENSEX": "SENSEX",
}


class OptionInstrumentRequestError(ValueError):
    """The requested index or expiry is invalid or cannot be resolved."""


class OptionInstrumentCommandError(RuntimeError):
    """The configured option-instrument CLI failed or returned invalid data."""


class XmTradeEdgeProAdvancedService:
    """Resolve the nearest eligible expiry and invoke the existing algoai CLI."""

    def __init__(self, config: Settings, instruments: InstrumentStore) -> None:
        self.config = config
        self.instruments = instruments

    @staticmethod
    def normalize_index(index: str) -> str:
        value = " ".join((index or "").strip().upper().replace("_", " ").split())
        canonical = _INDEX_ALIASES.get(value)
        if canonical is None:
            supported = ", ".join(sorted({"NIFTY", "BANKNIFTY", "MIDCPNIFTY", "SENSEX"}))
            raise OptionInstrumentRequestError(
                f"Unsupported index {index!r}; supported indexes: {supported}"
            )
        return canonical

    def resolve_expiry(self, index: str, now: datetime | None = None) -> str:
        """Pick the nearest expiry present in the instrument master.

        At/after 16:00 IST, a contract expiring today is treated as expired for
        default selection. Explicit expiry values bypass this automatic rule.
        """
        canonical = self.normalize_index(index)
        current = (now or datetime.now(IST)).astimezone(IST)
        today = current.date()
        eligible: set[date] = set()

        for record in self.instruments.all().values():
            underlying = str(
                record.get("underlying") or record.get("canonical") or ""
            ).strip().upper()
            underlying = " ".join(underlying.replace("_", " ").split())
            if _INDEX_ALIASES.get(underlying, underlying) != canonical:
                continue
            raw_expiry = str(record.get("expiry") or "").strip()
            if not raw_expiry:
                continue
            try:
                expiry_date = date.fromisoformat(raw_expiry[:10])
            except ValueError:
                logger.debug(
                    "Ignoring malformed option expiry index=%s expiry=%r",
                    canonical, raw_expiry,
                )
                continue
            if expiry_date < today:
                continue
            if expiry_date == today and current.time() >= EXPIRY_ROLLOVER_TIME:
                continue
            eligible.add(expiry_date)

        if not eligible:
            raise OptionInstrumentRequestError(
                f"No eligible {canonical} expiry found in the local instrument master; "
                "refresh all_instruments.json or supply an explicit expiry"
            )
        return min(eligible).isoformat()

    async def generate(
        self, index: str, expiry: str | None = None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]], str]:
        canonical = self.normalize_index(index)
        if expiry:
            try:
                resolved_expiry = date.fromisoformat(expiry.strip()).isoformat()
            except (AttributeError, ValueError) as exc:
                raise OptionInstrumentRequestError(
                    "expiry must use YYYY-MM-DD format"
                ) from exc
        else:
            resolved_expiry = self.resolve_expiry(canonical)

        executable = (self.config.xm_tradeedgepro_option_cli_executable or "algoai").strip()
        if not executable:
            raise OptionInstrumentCommandError(
                "XM_TRADEEDGEPRO_OPTION_CLI_EXECUTABLE is empty"
            )
        cwd_value = (self.config.xm_tradeedgepro_option_cli_cwd or "").strip()
        cwd = str(Path(cwd_value).expanduser()) if cwd_value else None
        timeout = float(self.config.xm_tradeedgepro_option_cli_timeout_seconds)

        command = [
            executable, "run", "index-option-instruments",
            "--index", canonical, "--expiry", resolved_expiry,
        ]
        logger.info(
            "XM-TRADEEDGE-ADV command_started index=%s expiry=%s executable=%s cwd=%s timeout_s=%.1f",
            canonical, resolved_expiry, executable, cwd or "<inherit>", timeout,
        )
        try:
            # Resolve globally installed commands (for example, algoai) using
            # the user's login-shell PATH while keeping the AlgoAI project cwd.
            # shlex.join safely quotes the command and its arguments.
            process = await asyncio.create_subprocess_exec(
                "bash",
                "-lc",
                shlex.join(command),
                cwd=cwd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout, stderr = await asyncio.wait_for(
                    process.communicate(), timeout=timeout
                )
            except asyncio.TimeoutError as exc:
                process.kill()
                await process.communicate()
                raise OptionInstrumentCommandError(
                    f"Option-instrument command timed out after {timeout:g} seconds"
                ) from exc
        except OptionInstrumentCommandError:
            logger.exception(
                "XM-TRADEEDGE-ADV command_timeout index=%s expiry=%s",
                canonical, resolved_expiry,
            )
            raise
        except (OSError, subprocess.SubprocessError) as exc:
            logger.exception(
                "XM-TRADEEDGE-ADV command_start_failed index=%s expiry=%s",
                canonical, resolved_expiry,
            )
            raise OptionInstrumentCommandError(
                f"Unable to start option-instrument command: {exc}"
            ) from exc

        stderr_text = stderr.decode("utf-8", errors="replace").strip()
        stdout_text = stdout.decode("utf-8", errors="replace").strip()
        if process.returncode != 0:
            logger.error(
                "XM-TRADEEDGE-ADV command_failed index=%s expiry=%s exit_code=%s stderr=%s",
                canonical, resolved_expiry, process.returncode, stderr_text[-1000:],
            )
            raise OptionInstrumentCommandError(
                f"Option-instrument command exited with code {process.returncode}: "
                f"{stderr_text[-500:] or 'no stderr output'}"
            )
        try:
            output = json.loads(stdout_text)
        except json.JSONDecodeError as exc:
            logger.error(
                "XM-TRADEEDGE-ADV invalid_json index=%s expiry=%s stdout=%s stderr=%s",
                canonical, resolved_expiry, stdout_text[-500:], stderr_text[-300:],
            )
            raise OptionInstrumentCommandError(
                "Option-instrument command did not return valid JSON"
            ) from exc

        if not isinstance(output, dict):
            raise OptionInstrumentCommandError(
                "Option-instrument command response must be a JSON object"
            )
        metadata = output.get("metadata")
        raw_instruments = output.get("instruments")
        if not isinstance(metadata, dict) or not isinstance(raw_instruments, list):
            raise OptionInstrumentCommandError(
                "Option-instrument command response must contain metadata and instruments"
            )

        normalized: list[dict[str, Any]] = []
        seen: set[str] = set()
        for position, item in enumerate(raw_instruments):
            if not isinstance(item, dict):
                logger.warning(
                    "XM-TRADEEDGE-ADV skipping malformed instrument index=%s position=%d",
                    canonical, position,
                )
                continue
            key = str(item.get("instrument_key") or "").strip()
            symbol = str(item.get("trading_symbol") or "").strip()
            if not key or "|" not in key or not symbol:
                logger.warning(
                    "XM-TRADEEDGE-ADV skipping invalid instrument index=%s position=%d",
                    canonical, position,
                )
                continue
            if key in seen:
                continue
            seen.add(key)
            option_chain = {
                name: value for name, value in item.items()
                if name not in {"instrument_key", "trading_symbol"}
            }
            normalized.append({
                "instrument_key": key,
                "trading_symbol": symbol,
                "option_chain": option_chain,
            })

        if not normalized:
            raise OptionInstrumentCommandError(
                "Option-instrument command returned no valid instruments"
            )
        maximum = self.config.xm_tradeedgepro_max_batch_size
        if len(normalized) > maximum:
            raise OptionInstrumentCommandError(
                f"Generated {len(normalized)} instruments, exceeding batch limit {maximum}"
            )

        metadata = dict(metadata)
        metadata.setdefault("index", canonical)
        metadata.setdefault("expiry", resolved_expiry)
        logger.info(
            "XM-TRADEEDGE-ADV command_completed index=%s expiry=%s instruments=%d",
            canonical, resolved_expiry, len(normalized),
        )
        return metadata, normalized, resolved_expiry
