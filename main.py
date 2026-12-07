import argparse
import json
from runner import run_interval_loop, run_once


def main() -> None:
    parser = argparse.ArgumentParser(description="NIFTY Option Chain + Antigravity Interval Watcher")
    parser.add_argument("--once", action="store_true", help="Run a single fetch + analysis cycle and exit")
    parser.add_argument("--force-agy", action="store_true", help="Force agy call even on quiet ticks")
    args = parser.parse_args()

    if args.once:
        record = run_once(force_agy=args.force_agy)
        print(json.dumps(record, indent=2, default=str))
    else:
        run_interval_loop()


if __name__ == "__main__":
    main()
