import argparse
import json
import logging
from contextlib import contextmanager

from runner import run_agy_test, run_interval_loop, run_once


@contextmanager
def _quiet_agy_console_logs():
    """Hide routine collection logs from the concise AGY-test console response."""
    changed_handlers = []
    for candidate in logging.root.manager.loggerDict.values():
        if not isinstance(candidate, logging.Logger):
            continue
        if not candidate.name.startswith("opc_watcher."):
            continue
        for handler in candidate.handlers:
            if isinstance(handler, logging.StreamHandler) and not isinstance(handler, logging.FileHandler):
                changed_handlers.append((handler, handler.level))
                handler.setLevel(logging.WARNING)
    try:
        yield
    finally:
        for handler, original_level in changed_handlers:
            handler.setLevel(original_level)


def _print_json(value) -> None:
    print(json.dumps(value, indent=2, ensure_ascii=False, default=str))


def _compact_once_output(record: dict) -> dict:
    """Keep the established one-cycle record shape but omit the strike-by-strike chain."""
    snapshot = record.get("snapshot") or {}
    compact_snapshot = {
        key: value
        for key, value in snapshot.items()
        if key not in {"option_chain", "baseline_scenarios"}
    }
    return {
        "ts_ist": record.get("ts_ist"),
        "quiet_tick": record.get("quiet_tick"),
        "snapshot": compact_snapshot,
        "analysis": record.get("analysis"),
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="NIFTY Option Chain + Antigravity Interval Watcher"
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run one fetch + analysis cycle and save the watcher record",
    )
    parser.add_argument(
        "--agy-test",
        action="store_true",
        help="Fetch the current option chain, run AGY once, and print the final analysis without saving watcher history",
    )
    parser.add_argument(
        "--force-agy",
        action="store_true",
        help="Force analysis on a quiet tick (used with --once)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Show the complete analysis and supporting market data instead of the concise final analysis",
    )
    args = parser.parse_args()

    if args.agy_test and args.once:
        parser.error("--agy-test and --once are separate run modes; choose one")
    if args.force_agy and not args.once:
        parser.error("--force-agy can only be used with --once")

    if args.agy_test:
        if args.verbose:
            record = run_agy_test(verbose=True)
        else:
            # Routine INFO logs are still written to log files, but the default
            # terminal response contains only the final analysis.
            with _quiet_agy_console_logs():
                record = run_agy_test(verbose=False)
        if args.verbose:
            _print_json(record)
        elif record.get("status") == "ok":
            _print_json(record.get("analysis") or {})
        else:
            _print_json({
                "status": record.get("status", "error"),
                "message": record.get("error")
                    or (record.get("analysis") or {}).get("error")
                    or (record.get("analysis") or {}).get("skipped")
                    or "Market analysis could not be completed.",
            })
    elif args.once:
        record = run_once(force_agy=args.force_agy, verbose=args.verbose)
        _print_json(record if args.verbose else _compact_once_output(record))
    else:
        run_interval_loop(verbose=args.verbose)


if __name__ == "__main__":
    main()
