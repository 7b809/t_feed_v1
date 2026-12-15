from pathlib import Path

from jinja2 import Environment, FileSystemLoader


ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "templates"


def test_xm_tradeedgepro_dashboard_extends_shared_base_template():
    environment = Environment(loader=FileSystemLoader(TEMPLATES))
    rendered = environment.get_template("xm_tradeedgepro.html").render()
    assert "Novag7 Trading" in rendered
    assert 'href="/" ' in rendered or 'href="/"' in rendered
    assert 'href="/xm-tradeedgepro"' in rendered
    assert 'id="index-select"' in rendered
    assert 'id="index-signal-body"' in rendered
    assert 'id="ce-table-body"' in rendered
    assert 'id="pe-table-body"' in rendered


def test_dashboard_escape_html_javascript_mapping_is_valid_and_complete():
    page = (TEMPLATES / "xm_tradeedgepro.html").read_text(encoding="utf-8")
    assert 'return {"&":"&amp;","<":"&lt;",">":"&gt;",\'"\':"&quot;","\'":"&#39;"}[ch];' in page
    assert 'return {"&":"&","<":"<",">":">",\'"\':"""' not in page


def test_dashboard_renders_underlying_index_signal_fields_from_batch_results():
    page = (TEMPLATES / "xm_tradeedgepro.html").read_text(encoding="utf-8")
    assert 'function renderIndexSignal(data)' in page
    assert 'option.instrument_type || "").toUpperCase() === "INDEX"' in page
    assert 'signal && signal.trade_id' in page
    assert 'signal && signal.initial_sl' in page
    assert 'signal && signal.tp1' in page
    assert 'signal && signal.ema150' in page
    assert 'signal && signal.macd_histogram' in page
    assert 'renderIndexSignal(data);' in page


def test_xm_tradeedgepro_dashboard_posts_advanced_batch_and_defaults_to_30_seconds():
    page = (TEMPLATES / "xm_tradeedgepro.html").read_text(encoding="utf-8")
    assert 'const API_URL = "/api/v1/xm-tradeedgepro/latest/batch";' in page
    assert "body: JSON.stringify(payload)" in page
    assert "const payload = { adv: true, index: indexSelect.value };" in page
    assert '<option value="30" selected>30 seconds</option>' in page
    assert 'cache: "no-store"' in page


def test_dashboard_route_is_registered_and_discoverable():
    main_source = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    assert '@app.get("/xm-tradeedgepro", include_in_schema=False)' in main_source
    assert '"xm_tradeedgepro_dashboard": "/xm-tradeedgepro"' in main_source
