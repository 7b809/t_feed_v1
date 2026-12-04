"""Custom ALGOAI help output."""
from algoai import __version__


def print_help() -> int:
    print(f"""ALGOAI CLI v{__version__}
Usage:
  algoai help
  algoai --help
  algoai --version
  algoai status [--env-file PATH]
  algoai skills
  algoai skills <skill-name>
  algoai skills --search <query>
  algoai skills --json
  algoai run [run-options] <skill-name> [extra context...]
  algoai run [run-options] "<natural-language task>"
  algoai [run-options] --prompt "<prompt>"
  algoai [run-options] "<prompt>"

Run options:
  -m, --model MODEL       Override the AGY model.
  --skip-permissions      Bypass AGY approval prompts (not trade authorization).
  --allow-write           Explicitly permit a write-capable skill.
  --output-format FMT     AGY transport protocol: text, json, or stream-json.
  --result-format FMT     Named-skill result: text or validated json (default: text).
  --script-args-json JSON JSON array of strings passed to a declared direct-Python handler.
  --index INDEX           Option-analysis index: NIFTY, BANKNIFTY, MIDCPNIFTY, SENSEX.
  --expiry EXPIRY         Option-analysis expiry (default: nearest).
  --window N              Option-analysis strike intervals (default: 12; range: 1-50).
  --final-decision        Return deterministic decision JSON only (CALL_BIAS/PUT_BIAS/NO_CLEAR_EDGE).
  --env-file PATH         Environment file (default: project .env).
  -y, --elapsed-log       Show elapsed-time progress.
  --progress-interval N   Progress interval in seconds (default: 5).

Examples:
  algoai skills
  algoai skills --search pnl
  algoai run upstox-funds --result-format json
  algoai run option-analysis
  algoai run option-analysis --index BANKNIFTY --expiry next_week --window 10
  algoai run option-analysis --result-format json
  algoai run option-analysis --final-decision
  algoai run option-analysis --index BANKNIFTY --expiry current_week --window 12 --final-decision
  algoai run upstox-orders-fetch --result-format json --script-args-json '[ "--kind", "all" ]'
  algoai run upstox-portfolio --result-format json --script-args-json '[ "--kind", "holdings" ]'
  algoai run upstox-margin --result-format json --script-args-json '[ "--kind", "brokerage", "--instrument", "NSE_EQ|<ISIN>", "--quantity", "1", "--transaction-type", "BUY", "--product", "D", "--price", "100" ]'
  algoai run "Analyse NIFTY option chain for current week and explain the JSON"
  algoai --skip-permissions --prompt "Existing free-form prompt"

Natural-language run:
  If the first argument after 'run' is not an installed skill name, AlgoAI treats
  the complete text as a task and routes it through AGY with the installed skill
  catalogue. Option-chain requests are recognized and executed by the native
  read-only Python handler; AGY then explains the validated JSON.
  For AI explanation plus JSON, leave --result-format at its default 'text'.
  Use 'algoai run option-analysis' for the predefined option-chain skill.
  Defaults: index=NIFTY, expiry=nearest, window=12. Use --index, --expiry and --window to override.
  Use --result-format json for raw validated option-chain JSON only; default text mode includes AGY explanation and complete JSON.
  Add --final-decision for deterministic calculation report as JSON only, including the complete source JSON and no prose outside the JSON object.

JSON mode:
  Available only for skills declaring execution: direct-python, script and result_schema.
  Handler arguments are passed only through --script-args-json as a JSON array of strings.
  Stdout is parsed and validated against the declared JSON Schema. Credentials and logs are never emitted to stdout.
  Write-capable skills still require --allow-write and their own explicit action confirmations.
""")
    return 0
