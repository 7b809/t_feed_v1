# ALGOAI CLI v2

The modular CLI retains the existing launch_upstox_agy.py entry point and ~/.local/bin/algoai wrapper contract.

## Commands

    algoai help
    algoai --version
    algoai status
    algoai skills
    algoai skills upstox-funds
    algoai run upstox-funds --result-format json
    algoai run option-analysis
    algoai run option-analysis --index BANKNIFTY --expiry next_week --window 10
    algoai run option-analysis --result-format json
    algoai run option-analysis --final-decision
    algoai run option-analysis --index BANKNIFTY --expiry current_week --window 12 --final-decision
    algoai run upstox-orders-fetch --result-format json --script-args-json '["--kind","all"]'
    algoai run upstox-portfolio --result-format json --script-args-json '["--kind","holdings"]'
    algoai run upstox-order --allow-write --result-format json --script-args-json '["--instrument","<instrument_key>","--quantity","1","--order-type","LIMIT","--price","100"]'
    algoai run upstox-gtt --allow-write --result-format json --script-args-json '["--instrument","<instrument_key>","--quantity","1","--entry-trigger","100","--sl-trigger","95","--target-trigger","110"]'\n    algoai run upstox-margin --result-format json --script-args-json '["--kind","brokerage","--instrument","NSE_EQ|<ISIN>","--quantity","1","--transaction-type","BUY","--product","D","--price","100"]'
    algoai run upstox-gtt-modify --allow-write --result-format json --script-args-json '["--gtt-order-id","<id>","--update","TARGET=300"]'
    algoai --skip-permissions --prompt "Existing free-form prompt"

## JSON result mode

--output-format controls AGY's output protocol. It does not define a skill's business-data schema.

--result-format json is a separate machine-readable result contract. It is available only for skills that declare a deterministic handler and JSON Schema in SKILL.md:

    execution: direct-python
    script: scripts/handler.py
    result_schema: schemas/result.schema.json

The CLI runs the declared Python script with the same injected Upstox access token and passes only explicit string arguments supplied in --script-args-json (a JSON array). It captures stdout, parses JSON, validates the schema, and emits only the validated JSON object to stdout. Errors and handler stderr go to stderr. Credentials and environment values are never included in output or execution logs.

Read-only JSON skills include funds, order fetch (normal and GTT), portfolio holdings/positions, and margin/brokerage calculations. Normal order placement and GTT placement have preview-first JSON handlers: --allow-write plus the exact preview hash is required for execution. GTT modification also has a direct JSON handler and requires --allow-write, its preview, exact state_fingerprint confirmation, re-fetch and verification.

Normal order placement and GTT placement now use direct JSON handlers that are preview-only by default. Do not use --skip-permissions or --allow-write as a substitute for explicit approval of the exact live order and preview hash.

## Skill discovery

Search precedence:
1. ALGOAI_SKILLS_DIR
2. ~/.config/algoai/skills
3. Application-root .agents/skills
4. Current-workspace .agents/skills

Earlier roots win on duplicate skill names. Relative explicit paths resolve against the application root. ALGOAI_APP_DIR can override the application root.

## Safety and logs

Write-capable skills require --allow-write; --skip-permissions independently bypasses AGY approval prompts and is not trade authorization. Exact action confirmations remain mandatory.

Execution metadata is appended to ~/.local/state/algoai/executions.jsonl (or ALGOAI_LOG_FILE). Prompts, tokens, and environment values are never logged. CLI modules use the standard library; existing token retrieval still requires python-dotenv and pymongo.


## Native natural-language skill routing

The `algoai run` command also accepts a natural-language task. If the first
argument is not an installed skill name, the CLI treats the complete text as a
task and launches the existing AGY agent with the discovered skill catalogue.
AGY selects the relevant installed skill and follows its SKILL.md instructions.
Named-skill invocations continue to work exactly as before.

Example:

    algoai run "Analyse NIFTY option chain for current week and give the JSON response with AI explanation"

For recognized option-chain requests, AlgoAI uses the native
`upstox-option-chain-analysis` direct-Python handler internally:

1. The CLI resolves index, expiry and window from the request (defaults:
   NIFTY, nearest expiry, window 12).
2. The existing JSON runner executes the declared script and validates its
   output against the skill's JSON Schema.
3. The existing token manager injects the current Upstox access token; no
   additional token store or MCP service is introduced.
4. The validated JSON is supplied to AGY for explanation. The AI response
   includes the original JSON, key observations and data-quality caveats.

Use the named-skill form with `--result-format json` when raw validated JSON
only is required. For a natural-language request with AI explanation and JSON,
leave `--result-format` at its default `text`.

The automatic option-chain path is read-only. It does not expose or execute
order placement, modification, cancellation, or other trading actions.


## Predefined option-analysis skill

The option-chain skill is registered under the primary name `option-analysis`.
The legacy name `upstox-option-chain-analysis` remains a supported alias. The
primary name appears in `algoai skills`, can be searched with
`algoai skills --search option-analysis`, and resolves to the existing SKILL.md,
Python handler and JSON schema. No duplicate handler or token manager is created.

Examples:

    algoai run option-analysis
    algoai run option-analysis --index NIFTY --expiry current_week --window 12
    algoai run option-analysis --index BANKNIFTY --expiry next_week --window 10
    algoai run option-analysis --result-format json

Defaults are `--index NIFTY`, `--expiry nearest` and `--window 12`.
Supported indices are NIFTY, BANKNIFTY, MIDCPNIFTY and SENSEX. Supported
relative expiries are nearest, current_week, next_week, far_week, current_month,
next_month and far_month; explicit YYYY-MM-DD dates are also accepted.
The window must be between 1 and 50.

The default text mode runs the existing read-only Python handler, validates
its JSON, then passes that exact payload to AGY for explanation and complete
JSON display. `--result-format json` emits only the validated JSON. Both modes
use the existing MongoDB-backed Upstox token manager. The predefined skill
does not place, modify or cancel orders.

The existing natural-language invocation remains supported:

    algoai run "Analyse NIFTY option chain for current week and explain the JSON"


## Deterministic option-chain final decision

The named option-analysis skill accepts --final-decision. This is an additional output mode; existing default AI explanation and --result-format json behaviour are retained unchanged.

    algoai run option-analysis --final-decision
    algoai run option-analysis --index NIFTY --expiry current_week --window 12 --final-decision

The mode fetches the option chain once using the existing direct-Python handler and MongoDB-backed Upstox token provider, validates the original result, and passes that exact in-memory payload to deterministic local calculations. Stdout contains one JSON object only. Calculation details, formulas, thresholds, raw inputs, evidence, caveats, and the complete source payload are included in the JSON.

Decision values are CALL_BIAS (bullish underlying bias), PUT_BIAS (bearish underlying bias), or NO_CLEAR_EDGE (insufficient/conflicting evidence). PCR >= 1.15 scores +2 bullish; PCR <= 0.75 scores +2 bearish. Underlying session change >= +0.15% scores +2 bullish; <= -0.15% scores +2 bearish. Near-ATM buildup contributes one point only for a net classification imbalance of at least two. A directional result requires two independent evidence groups and a score margin >= 2. These are explicit heuristics, not calibrated probabilities or a backtested win rate. OI changes and support/resistance are included as context, not standalone proof. Source errors fail closed to NO_CLEAR_EDGE. This mode remains strictly read-only.
