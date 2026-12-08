"""Regression tests for quantity- and lot-based regular order requests."""

from pydantic import ValidationError
import pytest

from models.order_models import PlaceOrderRequest
from services import order_service


def test_existing_quantity_based_request_is_unchanged():
    request = PlaceOrderRequest(
        instrument_token="NSE_FO|42760",
        trading_symbol="NIFTY 25950 CE 08 DEC 26",
        quantity=130,
    )

    quantity, lot_size, symbol = order_service._resolve_requested_quantity(request)

    assert quantity == 130
    assert lot_size is None
    assert symbol is None


@pytest.mark.parametrize(
    ("trading_symbol", "expected_symbol", "expected_lot_size"),
    [
        ("NIFTY 25950 CE 08 DEC 26", "NIFTY", 65),
        ("BANKNIFTY 60000 CE 08 DEC 26", "BANKNIFTY", 30),
        ("SENSEX 85000 CE 08 DEC 26", "SENSEX", 20),
    ],
)
def test_lot_mode_resolves_supported_index_symbols(
    monkeypatch, trading_symbol, expected_symbol, expected_lot_size
):
    calls = {}

    def fake_resolve_lot_size(instrument_token, symbol=None, strict=False):
        calls.update(
            instrument_token=instrument_token,
            symbol=symbol,
            strict=strict,
        )
        return expected_lot_size

    monkeypatch.setattr(order_service, "resolve_lot_size", fake_resolve_lot_size)
    request = PlaceOrderRequest(
        instrument_token="NSE_FO|42760",
        trading_symbol=trading_symbol,
        lot=2,
    )

    quantity, lot_size, symbol = order_service._resolve_requested_quantity(request)

    assert quantity == 2 * expected_lot_size
    assert lot_size == expected_lot_size
    assert symbol == expected_symbol
    assert calls == {
        "instrument_token": "NSE_FO|42760",
        "symbol": expected_symbol,
        "strict": False,
    }


def test_explicit_symbol_and_lot_size_override_are_supported(monkeypatch):
    def unexpected_resolver(*args, **kwargs):
        raise AssertionError("Resolver must not run when lot_size_override is supplied")

    monkeypatch.setattr(order_service, "resolve_lot_size", unexpected_resolver)
    request = PlaceOrderRequest(
        instrument_token="BSE_FO|12345",
        lot=3,
        symbol="SENSEX",
        lot_size_override=20,
    )

    quantity, lot_size, symbol = order_service._resolve_requested_quantity(request)

    assert quantity == 60
    assert lot_size == 20
    assert symbol == "SENSEX"


def test_request_rejects_quantity_and_lot_together():
    with pytest.raises(ValidationError):
        PlaceOrderRequest(
            instrument_token="NSE_FO|42760",
            quantity=130,
            lot=2,
        )


def test_lot_request_does_not_require_explicit_quantity():
    request = PlaceOrderRequest(
        instrument_token="NSE_FO|42760",
        trading_symbol="NIFTY 25950 CE 08 DEC 26",
        lot=2,
    )

    assert request.lot == 2
    # The default is retained for backwards compatibility but ignored by the
    # service whenever lot is supplied.
    quantity, lot_size, symbol = order_service._resolve_requested_quantity(request)
    assert quantity == 130
    assert lot_size == 65
    assert symbol == "NIFTY"
