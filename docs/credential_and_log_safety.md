# Credential and log-safety hardening

## Application safeguards

- Project log formatters redact Telegram Bot API tokens and common credential
  assignments after rendering the complete record, including tracebacks.
- Telegram handlers must not log request URLs, response bodies, raw exception
  messages, bot tokens, or authorization headers.
- Supertrend WebSocket logs record an endpoint label and exception class only;
  they do not persist exception text that could contain URL credentials.
- Daily Supertrend JSONL files are created before the first WebSocket frame.

## Required action after credential exposure

1. Revoke the exposed Telegram bot token with @BotFather and generate a replacement.
2. Update TELEGRAM_BOT_TOKEN in the deployment environment or secret store.
3. Restart the application so the process loads the replacement.
4. Remove/restrict old logs and backups containing the exposed token.
5. Never paste .env files, tokens, API keys, authorization headers, or
   credential-bearing URLs into support messages or issue trackers.

## Deployment verification

After deployment, send a Telegram test notification and inspect logs/ and
logs_text/. Confirm no bot token appears. Verify the expected daily files exist
under data/isolated/supertrend/ immediately after isolation starts, before the
first WebSocket frame.

Redaction protects future log output; it cannot revoke an already exposed token.
Token rotation is mandatory.