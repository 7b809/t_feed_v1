import argparse
import json

from runner import run_agy_test, run_interval_loop, run_once


def main() -> None:
    parser = argparse.ArgumentParser(
        description="NIFTY Option Chain + Antigravity Interval Watcher"
    )
    parser.add_argument("--once", action="store_true", help="Run one fetch + analysis cycle and save the watcher record")
    parser.add_argument(
        "--agy-test",
        action="store_true",
        help="Fetch the current option chain, run AGY once, print the response, and do not save watcher history",
    )
    parser.add_argument("--force-agy", action="store_true", help="Force analysis on a quiet tick (used with --once)")
    args = parser.parse_args()

    if args.agy_test and args.once:
        parser.error("--agy-test and --once are separate run modes; choose one")
    if args.force_agy and not args.once:
        parser.error("--force-agy can only be used with --once")

    if args.agy_test:
        record = run_agy_test()
        print(json.dumps(record, indent=2, ensure_ascii=False, default=str))
    elif args.once:
        record = run_once(force_agy=args.force_agy)
        print(json.dumps(record, indent=2, ensure_ascii=False, default=str))
    else:
        run_interval_loop()


if __name__ == "__main__":
    main()
