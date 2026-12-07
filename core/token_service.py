"""Fetch the current Upstox access token from the configured MongoDB document."""
import upstox_client
from upstox_client.rest import ApiException

from config import settings
from core.logger import get_logger
from core.mongo_client import get_mongo_db

logger = get_logger(__name__)


def fetch_access_token() -> str:
    """Read a fresh token on each service cycle; never cache it at import time."""
    required = {
        "APP_TOKENS_COLLECTION": settings.app_tokens_collection,
        "TOKEN_DOC_ID": settings.token_doc_id,
        "TOKEN_FIELD": settings.token_field,
    }
    missing = [name for name, value in required.items() if not value]
    if missing:
        raise RuntimeError(
            "Missing required token configuration: " + ", ".join(missing)
        )

    try:
        document = get_mongo_db()[settings.app_tokens_collection].find_one(
            {"_id": settings.token_doc_id}
        )
    except Exception as exc:
        logger.error("MongoDB token lookup failed (%s)", type(exc).__name__)
        raise RuntimeError("Unable to retrieve the Upstox token document") from exc

    if not document:
        raise RuntimeError("Configured Upstox token document was not found")

    token = document.get(settings.token_field)
    if not isinstance(token, str) or not token.strip():
        raise RuntimeError("Configured Upstox token field is missing or empty")

    logger.debug("Upstox access token retrieved from MongoDB")
    return token.strip()


def validate_access_token(token: str) -> bool:
    """Validate a token through the Upstox profile endpoint without logging it."""
    if not token or not token.strip():
        return False

    configuration = upstox_client.Configuration()
    configuration.access_token = token.strip()
    api_client = upstox_client.ApiClient(configuration)
    try:
        upstox_client.UserApi(api_client).get_profile(settings.upstox_api_version)
        logger.info("Upstox access token validation succeeded")
        return True
    except ApiException as exc:
        logger.warning(
            "Upstox access token validation failed (status=%s)",
            getattr(exc, "status", "unknown"),
        )
        return False
    except Exception as exc:
        logger.error("Unexpected token validation error (%s)", type(exc).__name__)
        return False
