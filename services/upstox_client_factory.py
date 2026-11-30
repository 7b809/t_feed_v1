"""Shared Upstox SDK client factory for read-only market-data services."""
from __future__ import annotations
import upstox_client
from core.config import UPSTOX_HTTP_TIMEOUT_SECONDS, UPSTOX_SANDBOX
from core.token_service import fetch_access_token

def get_upstox_api_client() -> upstox_client.ApiClient:
    """Create an authenticated SDK client using the token stored in MongoDB."""
    access_token = fetch_access_token()
    if not access_token:
        raise RuntimeError("A valid Upstox access token is unavailable.")
    configuration = upstox_client.Configuration(sandbox=UPSTOX_SANDBOX)
    configuration.access_token = access_token
    api_client = upstox_client.ApiClient(configuration)
    rest_client = getattr(api_client, "rest_client", None)
    pool_manager = getattr(rest_client, "pool_manager", None)
    if pool_manager is not None:
        pool_manager.connection_pool_kw["timeout"] = UPSTOX_HTTP_TIMEOUT_SECONDS
    return api_client
