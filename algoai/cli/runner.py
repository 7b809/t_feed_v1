"""Run named skills or route natural-language tasks through AGY."""
from __future__ import annotations

import json
import sys
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from algoai.core.agy_launcher import launch_agy_with_token, run_python_json
from algoai.utils.skill_parser import SkillMeta, find_skill
from algoai.cli.auto_router import detect_option_chain_request


def _safe_skill_file(skill: SkillMeta, relative: str) -> Path:
    candidate = (skill.path.parent / relative).resolve()
    try:
        candidate.relative_to(skill.path.parent.resolve())
    except ValueError:
        raise ValueError("Skill script/schema path must remain inside the skill directory.")
    if not candidate.is_file():
        raise FileNotFoundError(f"Declared skill file not found: {candidate}")
    return candidate


def _script_args(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"--script-args-json must be a valid JSON array: {exc}") from None
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError("--script-args-json must be a JSON array containing only strings.")
    if len(value) > 100:
        raise ValueError("--script-args-json accepts at most 100 arguments.")
    return value


def _emit_final_decision(skill: SkillMeta, args, script: Path, source_schema: dict,
                            decision_schema: dict, script_args: list[str]) -> int:
    """Fetch once, calculate locally, validate and emit exactly one JSON document."""
    from algoai.cli.option_decision import build_final_decision
    from algoai.utils.json_contract import validate_json_contract
    captured = StringIO()
    source = None
    execution_code = 1
    try:
        with redirect_stdout(captured):
            execution_code = run_python_json(
                script, source_schema, env_path=args.env_file, skill_name=skill.name,
                access_level=skill.access, script_args=script_args, write_authorized=False)
        raw = captured.getvalue().strip()
        source = json.loads(raw) if raw else None
        if not isinstance(source, dict):
            raise ValueError("Option-chain handler did not emit a JSON object.")
        report = build_final_decision(source)
        if execution_code != 0 and source.get("status") == "ok":
            report["status"] = "error"
            report["final_decision"].update({
                "decision": "NO_CLEAR_EDGE", "underlying_direction": "UNAVAILABLE",
                "suggested_option_side": "NONE", "confidence": "LOW",
                "summary": "The source handler exited unsuccessfully; no directional conclusion is emitted."})
    except Exception as exc:
        report = build_final_decision({
            "read_only": True, "status": "error",
            "index": getattr(args, "index", None) or "NIFTY",
            "expiry": getattr(args, "expiry", None) or "nearest", "error": str(exc)})
        report["market_data"]["complete_original_option_chain_json"] = source
    errors = validate_json_contract(report, decision_schema)
    if errors:
        report = build_final_decision({
            "read_only": True, "status": "error",
            "index": getattr(args, "index", None) or "NIFTY",
            "expiry": getattr(args, "expiry", None) or "nearest",
            "error": "Decision report schema validation failed: " + "; ".join(errors)})
        errors = validate_json_contract(report, decision_schema)
    print(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False))
    return 0 if report.get("status") == "ok" and not errors else 1


def _run_option_analysis(skill: SkillMeta, args, request, user_context: str = "") -> int:
    """Execute the existing read-only option-chain handler and optionally explain it with AGY."""
    if skill.access != "read-only":
        print("[BLOCKED] option-analysis requires a read-only skill.", file=sys.stderr)
        return 2
    if skill.execution != "direct-python" or not skill.script or not skill.result_schema:
        print("[ERROR] Option-analysis skill is missing its direct-Python JSON handler metadata.", file=sys.stderr)
        return 2
    if not 1 <= request.window <= 50:
        print("[ERROR] --window must be between 1 and 50.", file=sys.stderr)
        return 2
    if getattr(args, "script_args_json", None) or getattr(args, "strike_range", None) is not None:
        print("[ERROR] option-analysis uses --index, --expiry and --window; do not combine them with --script-args-json or --range.", file=sys.stderr)
        return 2

    try:
        script = _safe_skill_file(skill, skill.script)
        schema_path = _safe_skill_file(skill, skill.result_schema)
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        script_args = [
            "--index", request.index,
            "--expiry", request.expiry,
            "--window", str(request.window),
        ]
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    if getattr(args, "final_decision", False):
        if user_context.strip():
            print("[ERROR] --final-decision does not accept extra positional context; use --index, --expiry and --window.", file=sys.stderr)
            return 2
        if not skill.decision_schema:
            print("[ERROR] Option-analysis skill does not declare decision_schema.", file=sys.stderr)
            return 2
        try:
            decision_schema_path = _safe_skill_file(skill, skill.decision_schema)
            decision_schema = json.loads(decision_schema_path.read_text(encoding="utf-8"))
        except Exception as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            return 1
        return _emit_final_decision(skill, args, script, schema, decision_schema, script_args)

    if args.result_format == "json":
        if user_context.strip():
            print("[ERROR] Raw JSON mode does not accept positional context; use --index, --expiry and --window.", file=sys.stderr)
            return 2
        return run_python_json(
            script, schema, env_path=args.env_file, skill_name=skill.name,
            access_level=skill.access, script_args=script_args,
            write_authorized=False,
        )

    captured = StringIO()
    try:
        with redirect_stdout(captured):
            execution_code = run_python_json(
                script, schema, env_path=args.env_file, skill_name=skill.name,
                access_level=skill.access, script_args=script_args,
                write_authorized=False,
            )
        result_text = captured.getvalue().strip()
        result = json.loads(result_text)
    except Exception as exc:
        print(f"[ERROR] Could not execute the option-analysis handler: {exc}", file=sys.stderr)
        return 1

    if not isinstance(result, dict) or result.get("read_only") is not True:
        print("[ERROR] Option-analysis handler returned an invalid or non-read-only result.", file=sys.stderr)
        return 1

    task = (
        f"Analyse {request.index} option chain for expiry {request.expiry} "
        f"using a {request.window}-strike-interval window and explain the complete JSON."
    )
    if user_context.strip():
        task += "\nAdditional user context: " + user_context.strip()

    analysis_prompt = (
        "The native AlgoAI CLI has already executed the read-only "
        "upstox-option-chain-analysis skill and schema-validated the JSON below. "
        "Do not execute another market-data request. Treat this JSON as the sole source "
        "of live values. Do not invent missing values or overstate the signals.\n\n"
        "Respond with: (1) a concise market snapshot, (2) PCR and OI positioning, "
        "(3) support/resistance observations, (4) ATM premiums and Greeks, "
        "(5) upside/downside trigger observations, (6) data-quality caveats, "
        "and (7) the complete original JSON in a fenced json block. "
        "Clearly state that this is read-only analysis and not an order instruction. "
        "Distinguish measured data from interpretation. If status is error, explain "
        "the error and do not present a market bias.\n\n"
        f"User request: {task}\n"
        f"Execution exit code: {execution_code}\n"
        f"Validated option-chain JSON:\n```json\n{json.dumps(result, indent=2, ensure_ascii=False)}\n```\n"
    )
    return launch_agy_with_token(
        prompt=analysis_prompt, model=args.model,
        skip_permissions=args.skip_permissions, output_format=args.output_format,
        env_path=args.env_file, show_progress=args.elapsed_log,
        progress_interval=args.progress_interval, command_name="run",
        skill_name=skill.name, access_level=skill.access, allow_write=False,
    )


def _run_index_option_instruments(skill: SkillMeta, context: str, args) -> int:
    """Run the read-only instrument-listing skill and always emit its JSON array."""
    if skill.access != "read-only":
        print("[BLOCKED] index-option-instruments must be read-only.", file=sys.stderr)
        return 2
    if skill.execution != "direct-python" or not skill.script or not skill.result_schema:
        print("[ERROR] index-option-instruments is missing its direct-Python handler metadata.", file=sys.stderr)
        return 2
    if not getattr(args, "index", None):
        print("[ERROR] --index is required (for example: --index NIFTY).", file=sys.stderr)
        return 2
    if context.strip() or getattr(args, "script_args_json", None):
        print("[ERROR] This skill accepts --index, --expiry and --range; do not supply positional context or --script-args-json.", file=sys.stderr)
        return 2
    if getattr(args, "window", None) is not None or getattr(args, "final_decision", False):
        print("[ERROR] --window and --final-decision are not supported by index-option-instruments.", file=sys.stderr)
        return 2
    strike_range = getattr(args, "strike_range", None)
    if strike_range is not None and strike_range <= 0:
        print("[ERROR] --range must be greater than zero.", file=sys.stderr)
        return 2

    try:
        script = _safe_skill_file(skill, skill.script)
        schema_path = _safe_skill_file(skill, skill.result_schema)
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        script_args = ["--index", args.index]
        if getattr(args, "expiry", None):
            script_args.extend(["--expiry", args.expiry])
        if strike_range is not None:
            script_args.extend(["--range", str(strike_range)])
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    # This skill's contract is a JSON array even in the CLI's default text mode.
    return run_python_json(
        script, schema, env_path=args.env_file, skill_name=skill.name,
        access_level=skill.access, script_args=script_args, write_authorized=False,
    )


def _run_index_option_expiries(skill: SkillMeta, context: str, args) -> int:
    """Run the read-only expiry-list skill and emit schema-validated JSON."""
    if skill.access != "read-only":
        print("[BLOCKED] index-option-expiries must be read-only.", file=sys.stderr)
        return 2
    if skill.execution != "direct-python" or not skill.script or not skill.result_schema:
        print("[ERROR] index-option-expiries is missing its direct-Python handler metadata.", file=sys.stderr)
        return 2
    if not getattr(args, "index", None):
        print("[ERROR] --index is required (for example: --index NIFTY).", file=sys.stderr)
        return 2
    if context.strip() or getattr(args, "script_args_json", None):
        print("[ERROR] This skill accepts only --index; do not supply positional context or --script-args-json.", file=sys.stderr)
        return 2
    if any(getattr(args, field, None) is not None for field in ("expiry", "window", "strike_range")) or getattr(args, "final_decision", False):
        print("[ERROR] --expiry, --window, --range and --final-decision are not supported by index-option-expiries.", file=sys.stderr)
        return 2
    try:
        script = _safe_skill_file(skill, skill.script)
        schema_path = _safe_skill_file(skill, skill.result_schema)
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1
    return run_python_json(
        script, schema, env_path=args.env_file, skill_name=skill.name,
        access_level=skill.access, script_args=["--index", args.index],
        write_authorized=False,
    )



def _run_hedge_order_booking(skill: SkillMeta, context: str, args) -> int:
    """Run the write-capable hedge order handler with explicit execution gates."""
    if skill.access != "write-capable":
        print("[BLOCKED] hedge-order-booking must be write-capable.", file=sys.stderr)
        return 2
    if skill.execution != "direct-python" or not skill.script or not skill.result_schema:
        print("[ERROR] hedge-order-booking is missing its direct-Python handler metadata.", file=sys.stderr)
        return 2
    if context.strip() or getattr(args, "script_args_json", None):
        print("[ERROR] hedge-order-booking accepts only its explicit CLI flags.", file=sys.stderr)
        return 2
    if not getattr(args, "operation", None):
        print("[ERROR] --operation ENTRY or EXIT is required.", file=sys.stderr)
        return 2
    if args.execute and not args.allow_write:
        print("[BLOCKED] Live orders require both --execute and --allow-write.", file=sys.stderr)
        return 2
    if args.force_order and not args.execute:
        print("[BLOCKED] --force-order requires --execute --allow-write.", file=sys.stderr)
        return 2
    if any(getattr(args, field, None) is not None for field in ("window", "strike_range")) or getattr(args, "final_decision", False):
        print("[ERROR] --window, --range and --final-decision are not supported.", file=sys.stderr)
        return 2
    try:
        script = _safe_skill_file(skill, skill.script)
        schema = json.loads(_safe_skill_file(skill, skill.result_schema).read_text(encoding="utf-8"))
        script_args = ["--operation", args.operation]
        fields = [
            ("index", "--index"), ("expiry", "--expiry"),
            ("short_instrument_key", "--short-instrument-key"),
            ("hedge_instrument_key", "--hedge-instrument-key"),
            ("quantity", "--quantity"), ("position_id", "--position-id"),
            ("product", "--product"), ("order_type", "--order-type"),
            ("short_price", "--short-price"), ("hedge_price", "--hedge-price"),
            ("poll_seconds", "--poll-seconds"),
        ]
        for attr, flag in fields:
            value = getattr(args, attr, None)
            if value is not None:
                script_args.extend([flag, str(value)])
        if args.execute:
            script_args.append("--execute")
        if args.allow_write:
            script_args.append("--allow-write")
        if args.force_order:
            script_args.append("--force-order")
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1
    return run_python_json(
        script, schema, env_path=args.env_file, skill_name=skill.name,
        access_level=skill.access, script_args=script_args,
        write_authorized=bool(args.allow_write),
    )


def run_skill(skill: SkillMeta, context: str, args) -> int:
    requested_name = getattr(args, "skill_name", "").strip().casefold()
    if skill.name.casefold() == "hedge-order-booking" or requested_name == "hedge-order-booking":
        return _run_hedge_order_booking(skill, context, args)
    if skill.name.casefold() == "index-option-instruments" or requested_name == "index-option-instruments":
        return _run_index_option_instruments(skill, context, args)
    if skill.name.casefold() == "index-option-expiries" or requested_name == "index-option-expiries":
        return _run_index_option_expiries(skill, context, args)
    if skill.name.casefold() == "option-analysis" or requested_name in {"option-analysis", "upstox-option-chain-analysis"}:
        from algoai.cli.auto_router import OptionChainRequest
        request = OptionChainRequest(
            index=getattr(args, "index", None) or "NIFTY",
            expiry=getattr(args, "expiry", None) or "nearest",
            window=getattr(args, "window", None) if getattr(args, "window", None) is not None else 12,
        )
        return _run_option_analysis(skill, args, request, context)

    if getattr(args, "final_decision", False):
        print("[ERROR] --final-decision is only supported by option-analysis.", file=sys.stderr)
        return 2
    if any(getattr(args, field, None) is not None for field in ("index", "expiry", "window", "strike_range")):
        print("[ERROR] --index, --expiry and --window are only supported by option-analysis.", file=sys.stderr)
        return 2

    if skill.access == "write-capable" and not args.allow_write:
        print(f"[BLOCKED] Skill '{skill.name}' is marked write-capable. Re-run with --allow-write after reviewing its instructions.", file=sys.stderr)
        print("[SAFETY] --allow-write is separate from --skip-permissions and does not replace action-specific confirmations.", file=sys.stderr)
        return 2
    if args.result_format == "json":
        if skill.execution != "direct-python" or not skill.script or not skill.result_schema:
            print(f"[ERROR] Skill '{skill.name}' does not declare a validated JSON execution handler.", file=sys.stderr)
            print("[ERROR] Add execution: direct-python, script and result_schema to its SKILL.md before using --result-format json.", file=sys.stderr)
            return 2
        if context.strip():
            print("[ERROR] Direct JSON skills accept explicit --script-args-json, not free-form context.", file=sys.stderr)
            return 2
        try:
            script = _safe_skill_file(skill, skill.script)
            schema_path = _safe_skill_file(skill, skill.result_schema)
            schema = json.loads(schema_path.read_text(encoding="utf-8"))
            script_args = _script_args(args.script_args_json)
        except Exception as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            return 1
        return run_python_json(
            script, schema, env_path=args.env_file, skill_name=skill.name,
            access_level=skill.access, script_args=script_args,
            write_authorized=bool(args.allow_write),
        )
    if args.script_args_json:
        print("[ERROR] --script-args-json is only supported with --result-format json.", file=sys.stderr)
        return 2
    if skill.access == "unknown":
        print("[WARN] Skill access level is unknown; review its SKILL.md.", file=sys.stderr)
    if args.allow_write:
        print("[SAFETY] Write-capable skill execution explicitly enabled for this invocation.")
    prompt = (
        f"Read and follow the complete skill instructions in this file: {skill.path}\n"
        "Read the entire SKILL.md before acting. Follow all safety checks and output rules "
        "defined by the skill. Do not read .env or print credentials.\n"
    )
    if context.strip():
        prompt += "\nUser task/context:\n" + context.strip() + "\n"
    else:
        prompt += "\nPerform the task requested by the user for this skill. Ask for required missing parameters; do not invent them.\n"
    prompt += (
        "\nThe --allow-write flag, if supplied, only permits write-capable skill use. "
        "It does not replace exact order, cancellation, modification, or exit confirmations "
        "required by the skill."
    )
    return launch_agy_with_token(prompt=prompt, model=args.model,
        skip_permissions=args.skip_permissions, output_format=args.output_format,
        env_path=args.env_file, show_progress=args.elapsed_log,
        progress_interval=args.progress_interval, command_name="run",
        skill_name=skill.name, access_level=skill.access, allow_write=args.allow_write)

def _launch_auto_agent(prompt: str, skills: list[SkillMeta], args) -> int:
    """Ask AGY to select and use the best installed skill for a natural-language task."""
    if args.result_format == "json":
        print(
            "[ERROR] Natural-language runs return an AI explanation, not raw JSON. "
            "Omit --result-format json; the selected skill's JSON is included in the explanation.",
            file=sys.stderr,
        )
        return 2
    if args.script_args_json:
        print("[ERROR] --script-args-json requires an explicit skill name.", file=sys.stderr)
        return 2

    catalog = "\n".join(
        f"- {item.name} | access={item.access} | execution={item.execution} | "
        f"{item.description} | instructions={item.path}"
        for item in skills
    )
    agent_prompt = (
        "You are the native AlgoAI skill router. Select the most relevant installed skill "
        "from the catalog below for the user's task. Read its complete SKILL.md and follow "
        "its instructions. Do not invent a skill, endpoint, result, or parameter.\n\n"
        "Installed skill catalog:\n"
        f"{catalog or '(No installed skills were discovered.)'}\n\n"
        "Execution rules:\n"
        "- Prefer the most specific matching skill; do not use unrelated skills.\n"
        "- For a skill declaring execution: direct-python with script and result_schema, "
        "invoke it through the AlgoAI CLI using algoai run <skill-name> --result-format json "
        "--script-args-json with a JSON string array. Do not bypass its handler, token manager, "
        "or JSON schema validation.\n"
        "- Treat returned JSON as source data. Explain it without changing or fabricating values. "
        "Include the complete JSON when the user requests JSON.\n"
        "- Never print, request, or expose credentials or .env contents.\n"
        "- Never execute a write-capable skill unless the user explicitly supplied --allow-write; "
        "even then, follow that skill's separate action confirmations.\n"
        "- If no skill matches, answer normally and state that no dedicated skill was used.\n\n"
        f"User task:\n{prompt.strip()}\n"
    )
    return launch_agy_with_token(
        prompt=agent_prompt, model=args.model,
        skip_permissions=args.skip_permissions, output_format=args.output_format,
        env_path=args.env_file, show_progress=args.elapsed_log,
        progress_interval=args.progress_interval, command_name="run-auto",
        access_level="auto-routed", allow_write=args.allow_write,
    )


def run_auto(prompt: str, skills: list[SkillMeta], args) -> int:
    """Route a natural-language algoai run request to an installed skill."""
    if getattr(args, "final_decision", False):
        print("[ERROR] --final-decision requires: algoai run option-analysis --final-decision.", file=sys.stderr)
        return 2
    if args.result_format == "json":
        return _launch_auto_agent(prompt, skills, args)

    if args.script_args_json:
        print("[ERROR] --script-args-json requires an explicit skill name.", file=sys.stderr)
        return 2

    try:
        option_request = detect_option_chain_request(prompt)
    except ValueError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2

    if option_request is None:
        return _launch_auto_agent(prompt, skills, args)

    skill = find_skill(skills, "upstox-option-chain-analysis")
    if skill is None:
        print("[ERROR] The upstox-option-chain-analysis skill is not installed.", file=sys.stderr)
        return 1
    from algoai.cli.auto_router import OptionChainRequest
    return _run_option_analysis(
        skill, args,
        OptionChainRequest(
            index=option_request.index,
            expiry=option_request.expiry,
            window=option_request.window,
        ),
        prompt,
    )
