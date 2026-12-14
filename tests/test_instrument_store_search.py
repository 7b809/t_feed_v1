"""Tests for safe Market Engine V5 instrument-search configuration."""
import pytest

from app.services.instrument_store import InstrumentStore, InstrumentStoreError


def test_remote_search_rejects_url_without_hostname(tmp_path):
    store = InstrumentStore(
        tmp_path / "all_instruments.json",
        search_enabled=True,
        search_api_url="https:///api/v5/instruments/search",
        search_api_key="test-key",
    )

    with pytest.raises(InstrumentStoreError, match="INSTRUMENT_SEARCH_API_URL"):
        store.get("NSE_FO|58564")
