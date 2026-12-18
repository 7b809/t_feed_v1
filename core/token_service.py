"""Upstox access-token retrieval and validation."""
from core.config import APP_TOKENS_COLLECTION, UPSTOX_API_VERSION, UPSTOX_TOKEN_DOCUMENT_ID
from core.logger import get_logger
from core.mongo_client import get_mongo_db

logger = get_logger(__name__)


def fetch_access_token() -> str:
    doc = get_mongo_db()[APP_TOKENS_COLLECTION].find_one({"_id": UPSTOX_TOKEN_DOCUMENT_ID})
    token = (doc or {}).get("access_token")
    if not isinstance(token, str) or not token.strip():
        raise RuntimeError(
            f"Missing access_token in {APP_TOKENS_COLLECTION}/{UPSTOX_TOKEN_DOCUMENT_ID}"
        )
    logger.debug("Upstox access token retrieved from MongoDB")
    return token.strip()


def validate_access_token(token: str) -> bool:
    """Validate the token using Upstox's profile endpoint.

    The generated Upstox ApiClient does not expose a public close() method.
    Do not call unsupported cleanup methods after the request.
    """
    if not token or not token.strip():
        return False

    try:
        import upstox_client

        configuration = upstox_client.Configuration()
        configuration.access_token = token.strip()
        client = upstox_client.ApiClient(configuration)
        upstox_client.UserApi(client).get_profile(UPSTOX_API_VERSION)
        logger.info("Upstox access token validated")
        return True
    except Exception as exc:
        logger.warning("Upstox token validation failed: %s", type(exc).__name__)
        return False
