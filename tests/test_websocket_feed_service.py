from services.websocket_feed_service import WebSocketFeedManager

def test_xm_url_encodes_instrument_key():
    manager = WebSocketFeedManager()
    assert manager._feed_url("xm_tradeedgepro", "NSE_FO|58620") == (
        "wss://ema.novag7.in/ws/xm-tradeedgepro/NSE_FO%7C58620"
    )

def test_supertrend_index_url_uses_index_route():
    manager = WebSocketFeedManager()
    assert manager._feed_url("supertrend", "NSE_INDEX|Nifty 50") == (
        "wss://ema.novag7.in/ws/supertrend/interval/1m/index/NIFTY"
    )

def test_supertrend_option_url_uses_instrument_route():
    manager = WebSocketFeedManager()
    assert manager._feed_url("supertrend", "NSE_FO|58620") == (
        "wss://ema.novag7.in/ws/supertrend/interval/1m/instrument/NSE_FO%7C58620"
    )

def test_xm_ready_requires_feed_ready_not_connecting_ack():
    manager = WebSocketFeedManager()
    assert not manager._is_ready("xm_tradeedgepro", {"event": "connection_ack", "status": "connecting"})
    assert manager._is_ready("xm_tradeedgepro", {"event": "feed_ready", "status": "connected"})

def test_supertrend_ready_accepts_connected_ack():
    manager = WebSocketFeedManager()
    assert manager._is_ready("supertrend", {"event": "connection_ack", "status": "connected"})
    assert not manager._is_ready("supertrend", {"event": "connection_ack", "status": "connecting"})
