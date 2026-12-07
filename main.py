import argparse
import json

from runner import run_interval_loop, run_once


def main() -> None:
    parser = argparse.ArgumentParser(
        description="NIFTY Option Chain + Antigravity Interval Watcher"
    )
    parser.add_argument("--once", action="store_true", help="Run one fetch + analysis cycle")
    parser.add_argument("--force-agy", action="store_true", help="Force analysis on a quiet tick")
    args = parser.parse_args()

    if args.once:
        record = run_once(force_agy=args.force_agy)
        print(json.dumps(record, indent=2, ensure_ascii=False, default=str))
    else:
        run_interval_loop()


if __name__ == "__main__":
    main()
