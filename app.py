from flask import Flask, jsonify, render_template, request
import trading_core

app = Flask(__name__)


def _state_payload(state):
    return {
        "last_run": state.get("last_run"),
        "cycle_rows": state.get("cycle_rows", []),
        "latest_signals": state.get("latest_signals", []),
        "last_but_one": state.get("last_but_one", []),
        "new_live": state.get("new_live", []),
        "log_file": state.get("log_file"),
        "from_cache": state.get("from_cache", False),
        "is_fetching": state.get("is_fetching", False),
        "status_message": state.get("status_message", ""),
        "instruments": state.get("instruments", []),
        "instrument_count": state.get("instrument_count", 0),
        "global_instruments": state.get("global_instruments", []),
    }


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/state")
def api_state():
    state = trading_core.get_state()
    return jsonify(_state_payload(state))


@app.route("/api/refresh", methods=["POST"])
def api_refresh():
    force = request.args.get("force", "false").lower() in ("1", "true", "yes")
    state = trading_core.run_once_for_today(force=force)
    return jsonify(_state_payload(state))


# Gunicorn imports this module and does not execute the __main__ block.
# Start the daily snapshot preload/fetch during application import so the
# deployed dashboard does not remain in its initial empty state.
# Procfile intentionally configures one worker to avoid duplicate startup jobs.
_initial_load_thread = trading_core.start_initial_load()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False, use_reloader=False)
