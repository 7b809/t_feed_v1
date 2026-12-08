import argparse
import hashlib
import json
import re
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
PROMPT_FILE = BASE_DIR / "prompt.txt"
INPUT_FILE = BASE_DIR / "input.json"
HISTORY_FILE = BASE_DIR / "nifty_analysis_merged.json"
SCHEMA_FILE = BASE_DIR / "schema.json"
SESSION_STATE_FILE = BASE_DIR / "session_state.json"
OUT_JSON = BASE_DIR / "last_response.json"
OUT_TXT = BASE_DIR / "last_response.txt"

EFFORT_LEVEL = "low"  # low|medium|high|xhigh|max


def now_str() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")


def log_step(msg: str) -> None:
    print(f"[{now_str()}] [STEP] {msg}", flush=True)


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def heartbeat_10s(stop_event: threading.Event, start_perf: float) -> None:
    tick = 10
    while not stop_event.wait(timeout=1.0):
        elapsed = int(time.perf_counter() - start_perf)
        if elapsed >= tick:
            print(f"\r\033[2K[{now_str()}] [WAITING] agy still running... {tick}s elapsed", flush=True)
            tick += 10


def run_agy(args: list[str], payload: str, start_perf: float) -> subprocess.CompletedProcess:
    stop_event = threading.Event()
    hb = threading.Thread(target=heartbeat_10s, args=(stop_event, start_perf), daemon=True)
    hb.start()
    try:
        # In agy 1.5.25, --print expects an argument (-print), whereas piping stdin with
        # --effort and conversation/output flags runs non-interactively without needing --print.
        cmd = ["agy", "--effort", EFFORT_LEVEL, *args]
        return subprocess.run(
            cmd,
            input=payload,
            text=True,
            capture_output=True,
            cwd=str(BASE_DIR),
        )
    finally:
        stop_event.set()
        hb.join(timeout=2.0)
        print("\r\033[2K", end="", flush=True)


def extract_conversation_id(text: str) -> str | None:
    match = re.search(
        r"(?:conversation[_\s-]?id|session[_\s-]?id)\s*[:=]\s*['\"]?([A-Za-z0-9._:-]{6,})['\"]?",
        text,
        re.IGNORECASE,
    )
    return match.group(1) if match else None


def build_warmup_payload() -> str:
    prompt_text = PROMPT_FILE.read_text(encoding="utf-8").strip()
    history_data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    return (
        f"{prompt_text}\n\n"
        f"HISTORICAL_DATA (keep loaded for follow-up signal checks in this conversation):\n"
        f"{json.dumps(history_data, separators=(',', ':'))}\n\n"
        f"Reply with a short confirmation that the historical dataset is loaded and ready."
    )


def build_query_payload(input_file: Path = INPUT_FILE) -> str:
    prompt_text = PROMPT_FILE.read_text(encoding="utf-8").strip()
    input_data = json.loads(input_file.read_text(encoding="utf-8"))
    return (
        f"{prompt_text}\n\n"
        f"Analyze this current signal using the HISTORICAL_DATA already loaded in this conversation:\n"
        f"{json.dumps(input_data, indent=2)}"
    )


def main(
    input_file: Path = INPUT_FILE,
    out_json: Path = OUT_JSON,
    out_txt: Path = OUT_TXT,
) -> None:
    start_dt = datetime.now().astimezone()
    start_perf = time.perf_counter()
    print(f"Start Time : {start_dt.strftime('%Y-%m-%d %H:%M:%S %Z')}", flush=True)

    log_step("Checking prompt and dataset checksums...")
    dataset_hash = f"{sha256_file(PROMPT_FILE)}:{sha256_file(HISTORY_FILE)}"

    state = {}
    if SESSION_STATE_FILE.exists():
        state = json.loads(SESSION_STATE_FILE.read_text(encoding="utf-8"))

    session_valid = bool(state.get("dataset_hash") == dataset_hash)

    if not session_valid:
        log_step("Warming up conversation with prompt.txt and nifty_analysis_merged.json...")
        warm_res = run_agy([], build_warmup_payload(), start_perf)
        log_step(f"Completed: Warm-up exited with code {warm_res.returncode}")
        if warm_res.returncode != 0:
            print("Warm-up error:", flush=True)
            print(warm_res.stderr.strip() or warm_res.stdout.strip(), flush=True)
            raise SystemExit(warm_res.returncode)

        conv_id = extract_conversation_id(warm_res.stdout + "\n" + warm_res.stderr)
        state = {
            "conversation_id": conv_id,
            "dataset_hash": dataset_hash,
            "initialized_at": now_str(),
        }
        SESSION_STATE_FILE.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
        log_step(
            f"Saved session state to {SESSION_STATE_FILE.name} "
            f"(conversation_id={conv_id or 'latest/--continue'})"
        )

    log_step(f"Reading {input_file.name} and querying loaded conversation...")
    conv_args = (
        ["--conversation", state["conversation_id"]]
        if state.get("conversation_id")
        else ["--continue"]
    )

    query_args = [
        *conv_args,
        "--output-format",
        "json",
        "--json-schema",
        str(SCHEMA_FILE),
    ]
    res = run_agy(query_args, build_query_payload(input_file), start_perf)
    log_step(f"Completed: Query exited with code {res.returncode}")

    end_dt = datetime.now().astimezone()
    print(f"End Time   : {end_dt.strftime('%Y-%m-%d %H:%M:%S %Z')}", flush=True)
    print(f"Duration   : {time.perf_counter() - start_perf:.2f}s\n", flush=True)

    if res.returncode != 0:
        print("Error running agy:", flush=True)
        print(res.stderr.strip() or res.stdout.strip(), flush=True)
        raise SystemExit(res.returncode)

    log_step("Parsing response...")
    raw = res.stdout.strip()
    try:
        parsed = json.loads(raw)
        formatted = json.dumps(parsed, indent=2)
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(formatted + "\n", encoding="utf-8")
        log_step(f"Completed: Saved JSON response to {out_json}")
    except json.JSONDecodeError:
        formatted = raw
        out_txt.parent.mkdir(parents=True, exist_ok=True)
        out_txt.write_text(formatted + "\n", encoding="utf-8")
        log_step(f"Completed: Saved raw response to {out_txt.name}")

    print("\nResponse:\n" + formatted, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run the NIFTY signal analysis.")
    parser.add_argument("--input-file", type=Path, default=INPUT_FILE)
    parser.add_argument("--output-json", type=Path, default=OUT_JSON)
    parser.add_argument("--output-txt", type=Path, default=OUT_TXT)
    cli_args = parser.parse_args()
    main(cli_args.input_file, cli_args.output_json, cli_args.output_txt)
