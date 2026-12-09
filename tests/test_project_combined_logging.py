from core import logger as project_logger


def test_combined_project_log_is_mandatory_and_uses_fastapi_filename(tmp_path, monkeypatch):
    logs_dir = tmp_path / "logs"
    text_logs_dir = tmp_path / "logs_text"
    monkeypatch.setattr(project_logger, "LOGS_DIR", str(logs_dir))
    monkeypatch.setattr(project_logger, "TEXT_LOGS_DIR", str(text_logs_dir))
    monkeypatch.setattr(project_logger, "_COMBINED_LOG_HANDLER", None)
    monkeypatch.setattr(project_logger, "_COMBINED_TEXT_HANDLER", None)

    assert project_logger.PROJECT_LOG_NAME == "fastapp_project"
    assert project_logger.ENABLE_COMBINED_LOG is True

    logger = project_logger.get_logger("combined_log_mandatory_test_module.py")
    try:
        logger.info("combined log smoke test")
        for handler in logger.handlers:
            handler.flush()
        combined_file = logs_dir / "fastapp_project.log"
        assert combined_file.is_file()
        assert "combined log smoke test" in combined_file.read_text(encoding="utf-8")
    finally:
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()


def test_log_formatter_redacts_telegram_bot_tokens_and_secret_assignments():
    import logging

    formatter = project_logger.SecretRedactingFormatter("%(message)s")
    record = logging.LogRecord(
        "security_test", logging.ERROR, __file__, 1,
        "request failed url=https://api.telegram.org/bot123456:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef/sendMessage "
        "API_KEY=sample-secret-value TELEGRAM_BOT_TOKEN=another-secret-value Authorization: Bearer bearer-secret-value",
        (), None,
    )
    rendered = formatter.format(record)
    assert "123456:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef" not in rendered
    assert "sample-secret-value" not in rendered
    assert "another-secret-value" not in rendered
    assert "bearer-secret-value" not in rendered
    assert "[REDACTED]" in rendered
