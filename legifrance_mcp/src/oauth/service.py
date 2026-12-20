"""OAuth service module providing core OAuth 2.0 functionality.

This module implements OAuth 2.0 authorization server functionality including:
- Client management
- Authorization code flow with PKCE
- Token generation and validation
- JWT token handling
- Client credentials flow
- Refresh token flow
"""

import base64
import hashlib
import hmac
import secrets
import time
from typing import Any, Dict, List, Optional

from legifrance_mcp.src.settings import settings
from legifrance_mcp.src.storage.storage_service import StorageService
from legifrance_mcp.utils.pylogger import get_python_logger

logger = get_python_logger(settings.PYTHON_LOG_LEVEL)

# Global storage service for backward compatibility during transition
_storage_service: Optional[StorageService] = None


def generate_random_string(length: int = 32) -> str:
    """Generate a cryptographically secure random string."""
    chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
    return "".join(secrets.choice(chars) for _ in range(length))


def base64url_encode(data: bytes) -> str:
    """Base64 URL-safe encode without padding."""
    # Use standard base64.urlsafe_b64encode, but ensure correct padding removal
    encoded = base64.urlsafe_b64encode(data).decode("utf-8")
    return encoded.rstrip("=")


_CLIENT_SECRET_HASH_ALGORITHM = "sha256"
_CLIENT_SECRET_HASH_ITERATIONS = 390_000


def hash_client_secret(secret: str) -> str:
    """Hash a client secret for storage (salted PBKDF2-HMAC-SHA256).

    Client secrets must never be persisted in a form an attacker with
    read access to the database could reuse directly. The format is
    ``pbkdf2_sha256$<iterations>$<salt_hex>$<hash_hex>``, self-describing
    so the iteration count can be raised later without invalidating
    secrets hashed under a lower one.
    """
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        _CLIENT_SECRET_HASH_ALGORITHM,
        secret.encode("utf-8"),
        salt,
        _CLIENT_SECRET_HASH_ITERATIONS,
    )
    return f"pbkdf2_sha256${_CLIENT_SECRET_HASH_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_client_secret(secret: str, stored: str) -> bool:
    """Verify a client secret against its stored PBKDF2 hash, constant-time."""
    try:
        algorithm, iterations, salt_hex, digest_hex = stored.split("$")
        if algorithm != "pbkdf2_sha256":
            return False
        candidate = hashlib.pbkdf2_hmac(
            _CLIENT_SECRET_HASH_ALGORITHM,
            secret.encode("utf-8"),
            bytes.fromhex(salt_hex),
            int(iterations),
        )
        return hmac.compare_digest(candidate, bytes.fromhex(digest_hex))
    except (ValueError, AttributeError):
        return False


def verify_code_challenge(
    code_verifier: Optional[str], code_challenge: Optional[str]
) -> bool:
    """Verify PKCE code challenge using S256 method.

    Args:
        code_verifier: The original code verifier from the client
        code_challenge: The code challenge from the authorization request

    Returns:
        bool: True if verification succeeds, False otherwise
    """
    try:
        if code_verifier is None or code_challenge is None:
            return False

        # Compute SHA256 hash of the code verifier
        hash_bytes = hashlib.sha256(code_verifier.encode("utf-8")).digest()

        # Base64url encode the hash (without padding)
        computed_challenge = base64url_encode(hash_bytes)

        # Compare with the provided code challenge
        return computed_challenge == code_challenge

    except Exception as e:
        logger.error(f"PKCE verification failed with error: {e}")
        return False


class OAuthService:
    """OAuth service that manages OAuth 2.0 operations with dependency injection."""

    # Refresh tokens are stored with a generous TTL: the IdP's own expiry
    # is unknown to us, and StorageService.purge_expired() bounds table
    # growth regardless of how long rows live here.
    REFRESH_TOKEN_TTL_SECONDS = 30 * 24 * 3600

    def __init__(self, storage_service: StorageService):
        """Initialize OAuth service with storage dependency.

        Args:
            storage_service: The storage service instance to use for persistence
        """
        self.storage = storage_service

    async def resolve_client(self, client_id: str) -> Optional[Dict[str, Any]]:
        """Look up a client by id without authenticating it.

        Used by the ``/auth/authorize`` endpoint, which identifies the
        client by ``client_id`` only (the OAuth authorization-code + PKCE
        flow never presents a ``client_secret`` at the authorize step;
        client authentication happens at the token endpoint). Callers that
        need to *authenticate* the client must use
        :meth:`validate_client` instead.
        """
        return await self.storage.get_client(client_id)

    async def validate_client(
        self, client_id: str, client_secret: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """Authenticate a client by id (and secret, if the client is confidential).

        A confidential client (one with a stored ``secret``) must present a
        matching secret: omitting it -- or presenting a wrong one -- is a
        rejection, not a pass. Public clients (no stored secret) are
        accepted on id alone. The comparison is constant-time.
        """
        client = await self.storage.get_client(client_id)
        if not client:
            return None

        stored_secret = client.get("secret")
        if stored_secret:
            # Confidential client: require a matching secret. A missing
            # (None) or mismatched secret must NOT authenticate.
            if client_secret is None:
                return None
            if not verify_client_secret(client_secret, str(stored_secret)):
                return None

        return client

    async def create_authorization_code(
        self,
        client_id: str,
        redirect_uri: str,
        scope: Optional[str],
        code_challenge: str,
        code_challenge_method: str,
        state: str,
    ) -> str:
        """Create an authorization code."""
        auth_code = generate_random_string(32)
        code_data = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": scope or "read",
            "code_challenge": code_challenge,
            "code_challenge_method": code_challenge_method,
            "expires_at": time.time() + (10 * 60),  # 10 minutes
            "state": state,
        }

        await self.storage.store_authorization_code(auth_code, code_data)
        return auth_code

    async def add_token_to_code(self, code: str, token_set: Dict[str, Any]) -> None:
        """Attach the IdP's token set to an authorization code."""
        await self.storage.update_authorization_code_token(code, token_set)

    async def consume_authorization_code(self, code: str) -> Optional[Dict[str, Any]]:
        """Atomically fetch and delete an unexpired authorization code.

        Replaces the former validate-then-mark-as-used pair, whose gap
        allowed two concurrent redemptions of the same code to both pass
        validation. Returns the code data, or None if the code is
        unknown, expired, or was already consumed.
        """
        return await self.storage.consume_authorization_code(code)

    async def validate_refresh_token(
        self, refresh_token: str
    ) -> Optional[Dict[str, Any]]:
        """Validate refresh token."""
        refresh_data = await self.storage.get_refresh_token(refresh_token)
        if not refresh_data:
            return None

        expires_at = refresh_data.get("expires_at")
        if expires_at is not None and expires_at < time.time():
            return None

        return refresh_data

    async def register_client(
        self,
        client_name: str,
        redirect_uris: List[str],
        grant_types: Optional[List[str]] = None,
        response_types: Optional[List[str]] = None,
        scope: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Register a new OAuth client.

        If a client with the same name and redirect URIs already exists,
        its secret is rotated and returned rather than re-disclosing (or
        reusing) a previous one: only the PBKDF2 hash of a client secret
        is ever persisted (see :func:`hash_client_secret`), so a
        previously issued plaintext secret cannot be recovered to return
        it again. The insert-or-rotate is a single atomic statement in
        storage, so two concurrent registrations of the same client
        resolve to one winner instead of a check-then-insert race.
        """
        client_id = generate_random_string(16)
        plaintext_secret = generate_random_string(32)
        client_data = {
            "id": client_id,
            "secret": hash_client_secret(plaintext_secret),
            "name": client_name,
            "redirect_uris": redirect_uris,
            "grant_types": grant_types or ["authorization_code", "refresh_token"],
            "response_types": response_types or ["code"],
            "scope": scope or "read write",
            "created_at": time.time(),
        }

        row = await self.storage.register_client(client_data)

        if row is None:
            logger.error(f"Failed to persist client registration for '{client_name}'")
            raise RuntimeError("Failed to persist client registration")

        if row["id"] == client_data["id"]:
            logger.info(
                f"New client registered: {client_data['id']} for '{client_name}'"
            )
        else:
            logger.info(
                f"Rotated secret for existing client '{client_name}': {row['id']}"
            )

        return {
            "client_id": row["id"],
            "client_secret": plaintext_secret,
            "client_name": row["name"],
            "redirect_uris": row["redirect_uris"],
            "grant_types": row["grant_types"],
            "response_types": row["response_types"],
            "scope": row["scope"],
            "client_id_issued_at": int(row["created_at"]),
        }

    async def store_idp_refresh_token(
        self, client_id: str, refresh_token: str, scope: Optional[str] = None
    ) -> bool:
        """Persist an IdP refresh token so the refresh grant can exchange it.

        The token handed to the client IS the IdP refresh token, so the
        row is keyed by that value; the refresh grant looks the token up
        and finds the ``idp_refresh_token`` linkage it needs.
        """
        return await self.storage.store_refresh_token(
            refresh_token,
            {
                "client_id": client_id,
                "scope": scope,
                "expires_at": time.time() + self.REFRESH_TOKEN_TTL_SECONDS,
                "idp_refresh_token": refresh_token,
            },
        )

    async def rotate_refresh_token(
        self,
        old_token: str,
        client_id: str,
        new_token: str,
        scope: Optional[str] = None,
    ) -> bool:
        """Rotate a refresh token: persist the new one, then invalidate the old.

        The new row is stored first, so a storage failure leaves the old
        token usable rather than destroying it; the old row is deleted
        only once the replacement is safely persisted. The deletion is
        the race gate: if the old token is already gone (a concurrent
        refresh of the same token consumed it first), this returns False
        and the caller must not hand out the new credential.
        """
        if not await self.store_idp_refresh_token(client_id, new_token, scope):
            return False
        if old_token != new_token:
            return await self.storage.delete_refresh_token(old_token)
        return True

    async def revoke_token(
        self, token: str, token_type_hint: Optional[str] = None
    ) -> bool:
        """Invalidate a token issued by this server (RFC 7009).

        Deletes the matching ``oauth_refresh_tokens``/``oauth_access_tokens``
        rows, so a revoked refresh token fails the next refresh grant with
        ``invalid_grant``. ``token_type_hint`` (``access_token`` or
        ``refresh_token``) narrows the lookup; without a usable hint both
        rows are deleted. Access-token *liveness* is delegated to the IdP
        (introspection), so revoking an access token only clears local
        state -- the IdP keeps the token active until it expires.

        Returns True if at least one row was deleted; an unknown token is
        not an error (the endpoint responds 200 either way).
        """
        revoked = False
        if token_type_hint != "access_token":
            if await self.storage.delete_refresh_token(token):
                revoked = True
        if token_type_hint != "refresh_token":
            if await self.storage.delete_access_token(token):
                revoked = True
        return revoked


async def initialize_storage() -> StorageService:
    """Initialize the storage service. Call this during application startup.

    Returns:
        StorageService: The initialized storage service

    Raises:
        ValueError: If PostgreSQL configuration is missing
        ConnectionError: If PostgreSQL connection fails
    """
    global _storage_service

    if _storage_service is not None:
        logger.warning("Storage service already initialized")
        return _storage_service

    logger.info("Initializing PostgreSQL storage service")

    # Validate required configuration
    if not all(
        [
            settings.POSTGRES_HOST,
            settings.POSTGRES_PORT,
            settings.POSTGRES_DB,
            settings.POSTGRES_USER,
        ]
    ):
        missing = [
            name
            for name, value in [
                ("POSTGRES_HOST", settings.POSTGRES_HOST),
                ("POSTGRES_PORT", settings.POSTGRES_PORT),
                ("POSTGRES_DB", settings.POSTGRES_DB),
                ("POSTGRES_USER", settings.POSTGRES_USER),
            ]
            if not value
        ]
        raise ValueError(
            f"Missing required PostgreSQL configuration: {', '.join(missing)}"
        )

    # Create and connect storage service
    # Type assertions are safe here because we validated required fields above
    _storage_service = StorageService(
        host=str(settings.POSTGRES_HOST),
        port=int(settings.POSTGRES_PORT)
        if settings.POSTGRES_PORT is not None
        else 5432,
        database=str(settings.POSTGRES_DB),
        username=str(settings.POSTGRES_USER),
        password=(
            settings.POSTGRES_PASSWORD.get_secret_value()
            if settings.POSTGRES_PASSWORD
            else ""
        ),
        pool_size=settings.POSTGRES_POOL_SIZE,
        max_connections=settings.POSTGRES_MAX_CONNECTIONS,
    )
    await _storage_service.connect()
    logger.info("PostgreSQL storage service initialized successfully")

    return _storage_service


async def cleanup_storage() -> None:
    """Cleanup storage service. Call this during application shutdown."""
    global _storage_service
    if _storage_service is not None:
        logger.info("Disconnecting from PostgreSQL...")
        await _storage_service.disconnect()
        _storage_service = None
        logger.info("Storage service cleanup complete")
