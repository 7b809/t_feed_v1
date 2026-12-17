"""Telegram bot connectivity checks and formatted notifications."""
import requests

from core.config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID


class TelegramService:
    def __init__(self) -> None:
        if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
            raise RuntimeError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be configured")
        self.base_url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}"

    def validate(self) -> dict:
        response = requests.get(f"{self.base_url}/getMe", timeout=15)
        response.raise_for_status()
        payload = response.json()
        if not payload.get("ok"):
            raise RuntimeError(f"Telegram getMe failed: {payload}")
        return payload["result"]

    def send_message(self, text: str) -> None:
        response = requests.post(
            f"{self.base_url}/sendMessage",
            data={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=20,
        )
        response.raise_for_status()
        payload = response.json()
        if not payload.get("ok"):
            raise RuntimeError(f"Telegram sendMessage failed: {payload}")

    def send_feed_ready(self, indicator: str, trading_symbol: str, instrument_key: str) -> None:
        label = "XM-TradeEdgePro" if indicator == "xm_tradeedgepro" else "Supertrend 1-minute"
        message = "\\n".join([
            "✅ <b>LIVE WEBSOCKET FEED CONNECTED</b>",
            f"<b>Indicator:</b> {label}",
            f"<b>Trading symbol:</b> <code>{trading_symbol}</code>",
            f"<b>Instrument key:</b> <code>{instrument_key}</code>",
            "<b>Status:</b> Connected and receiving feed-ready confirmation.",
        ])
        self.send_message(message)

    def send_readiness(self, checks: dict, ready: bool, timestamp: str) -> None:
        status = "READY FOR EXECUTION" if ready else "NOT READY"
        icon = "✅" if ready else "❌"
        lines = [
            f"{icon} <b>NIFTY Consumer Agent — {status}</b>",
            f"<b>Time:</b> {timestamp}",
            "",
            f"{'✅' if checks.get('mongodb') else '❌'} MongoDB: {'Connected' if checks.get('mongodb') else 'Failed'}",
            f"{'✅' if checks.get('upstox_token') else '❌'} Upstox token: {'Validated' if checks.get('upstox_token') else 'Invalid / unavailable'}",
            f"{'✅' if checks.get('telegram') else '❌'} Telegram: {'Validated' if checks.get('telegram') else 'Unavailable'}",
        ]
        if not ready:
            failures = [name for name, ok in checks.items() if not ok]
            lines += ["", "<b>Failed checks:</b> " + ", ".join(failures)]
        else:
            lines += ["", "<b>Application is ready for scheduled NIFTY processing.</b>"]
        self.send_message("\\n".join(lines))

    def send_isolation(self, result: dict) -> None:
        instruments = result["instruments"]
        lines = [
            "✅ <b>NIFTY Instruments Isolated</b>",
            result["created_at_display"],
            "",
            f"<b>{result['isolated_strike']}</b>",
            "<i>CALCULATED TARGET STRIKE</i>",
            "",
            f"<b>NIFTY Last Price:</b> {result['last_price']}",
            f"<b>Calculated Strike:</b> {result['calculated_strike']}",
            f"<b>Isolated Strike:</b> {result['isolated_strike']}",
            f"<b>Selection:</b> {result['selection_type']}",
            "",
        ]
        for side in ("CE", "PE"):
            item = instruments.get(side)
            if item:
                lines += [
                    f"<b>{'Call Option' if side == 'CE' else 'Put Option'} ({side})</b>",
                    f"Trading symbol: <code>{item['trading_symbol']}</code>",
                    f"Instrument key: <code>{item['instrument_key']}</code>",
                    "",
                ]
            else:
                lines += [f"<b>{side}:</b> Not available for the selected strike", ""]

        lines += [
            "✅ <b>Selected instruments saved successfully.</b>",
            "<code>storage/isolated/instruments_data.json</code>",
        ]
        self.send_message("\\n".join(lines))
