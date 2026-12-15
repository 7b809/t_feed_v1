"""Offline tests for hedge-order-booking validation and SDK-only transport."""
import importlib.util
from pathlib import Path
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / ".agents" / "skills" / "hedge-order-booking" / "scripts" / "hedge_order_booking.py"
SPEC = importlib.util.spec_from_file_location("hedge_order_booking", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class HedgeOrderBookingTests(unittest.TestCase):
    def setUp(self):
        self.mapping = {"NIFTY": {"instrument_key": "NSE_INDEX|Nifty 50"}}

    def test_rejects_identical_legs(self):
        with self.assertRaises(ValueError):
            MODULE.validate_contracts("NIFTY", "2026-12-22", "NSE_FO|A", "NSE_FO|A", 65, self.mapping)

    def test_rejects_malformed_key(self):
        with self.assertRaises(ValueError):
            MODULE.validate_contracts("NIFTY", "2026-12-22", "25850CE", "NSE_FO|B", 65, self.mapping)

    def test_rejects_unknown_index(self):
        with self.assertRaises(ValueError):
            MODULE.validate_contracts("UNKNOWN", "2026-12-22", "NSE_FO|A", "NSE_FO|B", 65, self.mapping)

    def test_rejects_nonpositive_quantity(self):
        with self.assertRaises(ValueError):
            MODULE.validate_contracts("NIFTY", "2026-12-22", "NSE_FO|A", "NSE_FO|B", 0, self.mapping)

    def test_rejects_invalid_expiry_format(self):
        with self.assertRaises(ValueError):
            MODULE.validate_contracts("NIFTY", "22-12-2026", "NSE_FO|A", "NSE_FO|B", 65, self.mapping)

    def test_spread_metrics(self):
        result = MODULE.spread_metrics(199.85, 84.0, 150, 65)
        self.assertEqual(result["net_credit_points"], 115.85)
        self.assertEqual(result["max_profit_amount"], 7530.25)
        self.assertEqual(result["max_loss_amount"], 2219.75)

    def test_transport_uses_official_sdk_not_raw_http(self):
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertNotIn("urllib.request", source)
        self.assertNotIn("requests.", source)
        self.assertIn("upstox_client.OptionsApi", source)
        self.assertIn("upstox_client.OrderApiV3", source)

    def test_error_1010_is_not_retried(self):
        class FakeError(Exception):
            status = 403
            body = '{"error_code":1010,"error_name":"browser_signature_banned","ray_id":"ray-test"}'
        message = MODULE._sdk_error(FakeError())
        self.assertIn("was not retried", message)
        self.assertIn("ray-test", message)


if __name__ == "__main__":
    unittest.main()
