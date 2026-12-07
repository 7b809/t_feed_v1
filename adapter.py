import os
import sys
from contextlib import contextmanager
from datetime import datetime
from zoneinfo import ZoneInfo
from config import settings

IST = ZoneInfo("Asia/Kolkata")


@contextmanager
def _in_isolation_service_dir():
    svc_dir = settings.isolation_service_dir
    prev_cwd = os.getcwd()
    added_to_path = False
    if svc_dir and svc_dir not in sys.path:
        sys.path.insert(0, svc_dir)
        added_to_path = True
    try:
        if svc_dir and os.path.isdir(svc_dir):
            os.chdir(svc_dir)
        yield
    finally:
        os.chdir(prev_cwd)
        if added_to_path and svc_dir in sys.path:
            sys.path.remove(svc_dir)


def fetch_raw_chain() -> dict:
    with _in_isolation_service_dir():
        from services.option_chain_service import get_filtered_option_chain

        return get_filtered_option_chain(
            instrument_key=settings.instrument_key,
            strike_range=settings.strike_range,
        )
