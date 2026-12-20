import asyncio
import hashlib
import time
from unittest.mock import AsyncMock, Mock, patch

import pytest
from pydantic import SecretStr

from legifrance_mcp.src.oauth.service import (
    OAuthService,
    base64url_encode,
    cleanup_storage,
    generate_random_string,
    hash_client_secret,
    initialize_storage,
    verify_client_secret,
    verify_code_challenge,
)
from legifrance_mcp.src.storage.storage_service import StorageService


class TestUtilityFunctions:
    """Test utility functions in oauth_service."""

    def test_generate_random_string_default_length(self):
        """Test generating random string with default length."""
        result = generate_random_string()
        assert len(result) == 32
        assert all(
            c in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
            for c in result
        )

    def test_generate_random_string_custom_length(self):
        """Test generating random string with custom length."""
        result = generate_random_string(16)
        assert len(result) == 16

        result = generate_random_string(64)
        assert len(result) == 64

    def test_generate_random_string_uniqueness(self):
        """Test that generated strings are unique."""
        results = [generate_random_string() for _ in range(100)]
        assert len(set(results)) == 100  # All should be unique

    def test_base64url_encode(self):
        """Test base64 URL-safe encoding."""
        test_data = b"hello world"
        result = base64url_encode(test_data)

        # Should not contain padding
        assert "=" not in result
        # Should be URL-safe
        assert "+" not in result
        assert "/" not in result

    def test_base64url_encode_empty(self):
        """Test base64 URL-safe encoding with empty data."""
        result = base64url_encode(b"")
        assert result == ""

    def test_verify_code_challenge_valid(self):
        """Test PKCE code challenge verification with valid data."""
        code_verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
        # Compute expected challenge
        hash_bytes = hashlib.sha256(code_verifier.encode("utf-8")).digest()
        expected_challenge = base64url_encode(hash_bytes)

        result = verify_code_challenge(code_verifier, expected_challenge)
        assert result is True

    def test_verify_code_challenge_invalid(self):
        """Test PKCE code challenge verification with invalid data."""
        code_verifier = "valid_verifier"
        wrong_challenge = "wrong_challenge"

        result = verify_code_challenge(code_verifier, wrong_challenge)
        assert result is False

    def test_verify_code_challenge_error_handling(self):
        """Test PKCE code challenge verification error handling."""
        # Test with invalid input that causes an exception
        with patch("legifrance_mcp.src.oauth.service.hashlib.sha256") as mock_sha256:
            mock_sha256.side_effect = Exception("Hash error")

            result = verify_code_challenge("verifier", "challenge")
            assert result is False


class TestStorageService:
    """Test storage service management."""

    @pytest.mark.asyncio
    async def test_initialize_storage_success(self):
        """Test successful storage initialization."""
        mock_storage = AsyncMock()
        mock_storage.connect = AsyncMock()

        with patch(
            "legifrance_mcp.src.oauth.service.StorageService"
        ) as mock_storage_class:
            mock_storage_class.return_value = mock_storage
            with patch("legifrance_mcp.src.oauth.service.settings") as mock_settings:
                mock_settings.POSTGRES_HOST = "localhost"
                mock_settings.POSTGRES_PORT = 5432
                mock_settings.POSTGRES_DB = "testdb"
                mock_settings.POSTGRES_USER = "testuser"
                mock_settings.POSTGRES_PASSWORD = SecretStr("testpass")
                mock_settings.POSTGRES_POOL_SIZE = 10
                mock_settings.POSTGRES_MAX_CONNECTIONS = 20

                result = await initialize_storage()

                mock_storage_class.assert_called_once_with(
                    host="localhost",
                    port=5432,
                    database="testdb",
                    username="testuser",
                    password="testpass",
                    pool_size=10,
                    max_connections=20,
                )
                mock_storage.connect.assert_called_once()
                assert result == mock_storage

    @pytest.mark.asyncio
    async def test_initialize_storage_missing_config(self):
        """Test storage initialization with missing configuration."""
        with patch("legifrance_mcp.src.oauth.service._storage_service", None):
            with patch("legifrance_mcp.src.oauth.service.settings") as mock_settings:
                mock_settings.POSTGRES_HOST = None
                mock_settings.POSTGRES_PORT = 5432
                mock_settings.POSTGRES_DB = "testdb"
                mock_settings.POSTGRES_USER = "testuser"

                with pytest.raises(
                    ValueError, match="Missing required PostgreSQL configuration"
                ):
                    await initialize_storage()

    @pytest.mark.asyncio
    async def test_initialize_storage_already_initialized(self):
        """Test storage initialization when already initialized."""
        mock_storage = Mock()
        with patch("legifrance_mcp.src.oauth.service._storage_service", mock_storage):
            result = await initialize_storage()
            assert result == mock_storage

    @pytest.mark.asyncio
    async def test_cleanup_storage_with_service(self):
        """Test storage cleanup when service exists."""
        mock_storage = AsyncMock()
        mock_storage.disconnect = AsyncMock()

        with patch("legifrance_mcp.src.oauth.service._storage_service", mock_storage):
            await cleanup_storage()
            mock_storage.disconnect.assert_called_once()

    @pytest.mark.asyncio
    async def test_cleanup_storage_without_service(self):
        """Test storage cleanup when no service exists."""
        with patch("legifrance_mcp.src.oauth.service._storage_service", None):
            # Should not raise any exception
            await cleanup_storage()


class TestClientManagement:
    """Test client management functions."""

    @pytest.mark.asyncio
    async def test_validate_client_success(self):
        """Test successful client validation."""
        mock_storage = AsyncMock()
        mock_storage.get_client.return_value = {
            "id": "client123",
            "secret": hash_client_secret("secret123"),
            "name": "Test Client",
        }

        service = OAuthService(mock_storage)
        result = await service.validate_client("client123", "secret123")

        mock_storage.get_client.assert_called_once_with("client123")
        assert result is not None
        assert result["id"] == "client123"

    @pytest.mark.asyncio
    async def test_validate_client_not_found(self):
        """Test client validation when client not found."""
        mock_storage = AsyncMock()
        mock_storage.get_client.return_value = None

        service = OAuthService(mock_storage)
        result = await service.validate_client("client123", "secret123")
        assert result is None

    @pytest.mark.asyncio
    async def test_validate_client_wrong_secret(self):
        """Test client validation with wrong secret."""
        mock_storage = AsyncMock()
        mock_storage.get_client.return_value = {
            "id": "client123",
            "secret": hash_client_secret("correct_secret"),
            "name": "Test Client",
        }

        service = OAuthService(mock_storage)
        result = await service.validate_client("client123", "wrong_secret")
        assert result is None

    @pytest.mark.asyncio
    async def test_validate_client_confidential_client_without_secret_rejected(self):
        """A confidential client that presents no secret must NOT authenticate.

        Regression test for the auth bypass where omitting client_secret
        skipped the secret check entirely (the token/introspect endpoints
        are reachable with only a public client_id).
        """
        mock_storage = AsyncMock()
        mock_storage.get_client.return_value = {
            "id": "client123",
            "secret": "secret123",
            "name": "Test Client",
        }

        service = OAuthService(mock_storage)
        result = await service.validate_client("client123")
        assert result is None

    @pytest.mark.asyncio
    async def test_validate_client_public_client_accepted_without_secret(self):
        """A client with no stored secret (public client) authenticates on id alone."""
        mock_storage = AsyncMock()
        mock_storage.get_client.return_value = {
            "id": "client123",
            "secret": None,
            "name": "Test Client",
        }

        service = OAuthService(mock_storage)
        result = await service.validate_client("client123")
        assert result is not None
        assert result["id"] == "client123"

    @pytest.mark.asyncio
    async def test_validate_client_uses_constant_time_comparison(self):
        """Secret comparison must go through hmac.compare_digest."""
        storage = AsyncMock()
        storage.get_client.return_value = {
            "id": "client123",
            "secret": hash_client_secret("secret123"),
        }
        service = OAuthService(storage)

        with patch(
            "legifrance_mcp.src.oauth.service.hmac.compare_digest",
            return_value=True,
        ) as mock_compare:
            # A deliberately wrong secret still "succeeds" because
            # compare_digest is patched to always return True: this proves
            # the comparison actually goes through it rather than, say, a
            # plain `==`.
            result = await service.validate_client("client123", "wrong_secret")
            assert result is not None
            mock_compare.assert_called_once()

    @pytest.mark.asyncio
    async def test_resolve_client_lookup_without_secret(self):
        """resolve_client is a pure lookup: no secret required, no secret checked."""
        mock_storage = AsyncMock()
        mock_storage.get_client.return_value = {
            "id": "client123",
            "secret": "secret123",
            "redirect_uris": ["http://localhost:3000/callback"],
        }

        service = OAuthService(mock_storage)
        result = await service.resolve_client("client123")
        assert result is not None
        assert result["id"] == "client123"

    @pytest.mark.asyncio
    async def test_register_client_new(self):
        """Test registering a new client."""
        mock_storage = AsyncMock()
        created_row = {
            "id": "client123",
            "secret": "secret123",
            "name": "Test Client",
            "redirect_uris": ["http://localhost:3000/callback"],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "scope": "read write",
            "created_at": time.time(),
        }
        mock_storage.register_client.return_value = created_row

        service = OAuthService(mock_storage)
        with patch(
            "legifrance_mcp.src.oauth.service.generate_random_string"
        ) as mock_gen:
            mock_gen.side_effect = ["client123", "secret123"]

            result = await service.register_client(
                "Test Client", ["http://localhost:3000/callback"]
            )

        assert result["client_id"] == "client123"
        assert result["client_secret"] == "secret123"
        assert result["client_name"] == "Test Client"
        # The atomic insert-or-fetch is a single storage call.
        mock_storage.register_client.assert_called_once()

    @pytest.mark.asyncio
    async def test_register_client_existing(self):
        """Re-registering an existing client rotates its secret.

        Storage's ON CONFLICT DO UPDATE path keeps the existing client_id
        but stores the hash of the freshly generated secret; the service
        must return that new plaintext secret, never the old one (which,
        being hashed at rest, it cannot recover anyway).
        """
        existing_row = {
            "id": "existing123",
            "secret": hash_client_secret("old_secret_now_invalid"),
            "name": "Test Client",
            "redirect_uris": ["http://localhost:3000/callback"],
            "grant_types": ["authorization_code"],
            "response_types": ["code"],
            "scope": "read write",
            "created_at": 1234567890,
        }

        mock_storage = AsyncMock()
        mock_storage.register_client.return_value = existing_row

        service = OAuthService(mock_storage)
        with patch(
            "legifrance_mcp.src.oauth.service.generate_random_string"
        ) as mock_gen:
            mock_gen.side_effect = ["new_client_id", "new_secret"]

            result = await service.register_client(
                "Test Client", ["http://localhost:3000/callback"]
            )

        assert result["client_id"] == "existing123"
        assert result["client_secret"] == "new_secret"
        assert result["client_id_issued_at"] == 1234567890
        # What storage actually persisted is a hash, not the plaintext.
        persisted_secret = mock_storage.register_client.call_args[0][0]["secret"]
        assert persisted_secret != "new_secret"
        assert verify_client_secret("new_secret", persisted_secret)

    @pytest.mark.asyncio
    async def test_register_client_storage_failure(self):
        """Test client registration when storage fails."""
        mock_storage = AsyncMock()
        mock_storage.register_client.return_value = None

        service = OAuthService(mock_storage)
        with pytest.raises(RuntimeError, match="Failed to persist client registration"):
            await service.register_client(
                "Test Client", ["http://localhost:3000/callback"]
            )


class TestAuthorizationCodeFlow:
    """Test authorization code flow functions."""

    @pytest.mark.asyncio
    async def test_create_authorization_code(self):
        """Test creating authorization code."""
        mock_storage = AsyncMock()
        mock_storage.store_authorization_code.return_value = True

        service = OAuthService(mock_storage)
        with patch(
            "legifrance_mcp.src.oauth.service.generate_random_string",
            return_value="code123",
        ):
            result = await service.create_authorization_code(
                "client123",
                "http://localhost:3000/callback",
                "read",
                "challenge123",
                "S256",
                "state_123",
            )

            assert result == "code123"
            mock_storage.store_authorization_code.assert_called_once()

    @pytest.mark.asyncio
    async def test_add_token_to_code(self):
        """Test adding token to authorization code."""
        mock_storage = AsyncMock()
        mock_storage.update_authorization_code_token.return_value = True

        token_set = {"access_token": "token123", "refresh_token": "refresh123"}

        service = OAuthService(mock_storage)
        await service.add_token_to_code("code123", token_set)
        mock_storage.update_authorization_code_token.assert_called_once_with(
            "code123", token_set
        )

    @pytest.mark.asyncio
    async def test_consume_authorization_code_returns_data(self):
        """Consuming a code returns the stored data (storage already enforced
        atomicity and expiry)."""
        code_row = {
            "client_id": "client123",
            "redirect_uri": "http://localhost:3000/callback",
            "scope": "read",
            "code_challenge": "challenge123",
            "code_challenge_method": "S256",
            "idp_token": None,
            "expires_at": time.time() + 600,
            "state": "state123",
        }
        mock_storage = AsyncMock()
        mock_storage.consume_authorization_code.return_value = code_row

        service = OAuthService(mock_storage)
        result = await service.consume_authorization_code("code123")

        assert result == code_row
        mock_storage.consume_authorization_code.assert_called_once_with("code123")

    @pytest.mark.asyncio
    async def test_consume_authorization_code_not_found(self):
        """Consuming an unknown, expired, or already-consumed code returns None."""
        mock_storage = AsyncMock()
        mock_storage.consume_authorization_code.return_value = None

        service = OAuthService(mock_storage)
        result = await service.consume_authorization_code("code123")

        assert result is None


class TestRefreshTokenManagement:
    """Test refresh token persistence, rotation, revocation, and validation."""

    @pytest.mark.asyncio
    async def test_store_idp_refresh_token(self):
        """Storing an IdP refresh token persists the idp linkage."""
        mock_storage = AsyncMock()
        mock_storage.store_refresh_token.return_value = True

        service = OAuthService(mock_storage)
        before = time.time()
        result = await service.store_idp_refresh_token(
            "client123", "EXAMPLE_IDP_REFRESH_TOKEN", "read"  # notsecret
        )
        after = time.time()

        assert result is True
        mock_storage.store_refresh_token.assert_called_once()
        stored_token, token_data = mock_storage.store_refresh_token.call_args[0]
        assert stored_token == "EXAMPLE_IDP_REFRESH_TOKEN"  # notsecret
        assert token_data["client_id"] == "client123"
        assert token_data["scope"] == "read"
        # The refresh grant looks the row up by token and needs the IdP
        # token stored alongside it, or it can never exchange anything.
        assert token_data["idp_refresh_token"] == "EXAMPLE_IDP_REFRESH_TOKEN"  # notsecret
        assert (
            before + service.REFRESH_TOKEN_TTL_SECONDS
            <= token_data["expires_at"]
            <= after + service.REFRESH_TOKEN_TTL_SECONDS
        )

    @pytest.mark.asyncio
    async def test_store_idp_refresh_token_failure(self):
        """Storage failure propagates as a False result."""
        mock_storage = AsyncMock()
        mock_storage.store_refresh_token.return_value = False

        service = OAuthService(mock_storage)
        assert await service.store_idp_refresh_token("client123", "tok") is False

    @pytest.mark.asyncio
    async def test_rotate_refresh_token(self):
        """Rotation stores the new token first, then deletes the old one."""
        calls = []

        async def fake_store(token, data):
            calls.append(("store", token))
            return True

        async def fake_delete(token):
            calls.append(("delete", token))
            return True

        mock_storage = AsyncMock()
        mock_storage.store_refresh_token.side_effect = fake_store
        mock_storage.delete_refresh_token.side_effect = fake_delete

        service = OAuthService(mock_storage)
        result = await service.rotate_refresh_token(
            "old_token", "client123", "new_token", "read"
        )

        assert result is True
        # Order matters: if storing the replacement failed, the old token
        # must still be usable, so the delete only happens after a success.
        assert calls == [("store", "new_token"), ("delete", "old_token")]

    @pytest.mark.asyncio
    async def test_rotate_refresh_token_same_token(self):
        """When the IdP does not rotate, the row is refreshed in place."""
        mock_storage = AsyncMock()
        mock_storage.store_refresh_token.return_value = True

        service = OAuthService(mock_storage)
        result = await service.rotate_refresh_token(
            "same_token", "client123", "same_token"
        )

        assert result is True
        mock_storage.store_refresh_token.assert_called_once()
        mock_storage.delete_refresh_token.assert_not_called()

    @pytest.mark.asyncio
    async def test_rotate_refresh_token_store_failure(self):
        """If storing the replacement fails, the old token is kept."""
        mock_storage = AsyncMock()
        mock_storage.store_refresh_token.return_value = False

        service = OAuthService(mock_storage)
        result = await service.rotate_refresh_token(
            "old_token", "client123", "new_token"
        )

        assert result is False
        mock_storage.delete_refresh_token.assert_not_called()

    @pytest.mark.asyncio
    async def test_rotate_refresh_token_already_consumed(self):
        """The delete result gates rotation: a lost race returns False."""
        mock_storage = AsyncMock()
        mock_storage.store_refresh_token.return_value = True
        mock_storage.delete_refresh_token.return_value = False

        service = OAuthService(mock_storage)
        result = await service.rotate_refresh_token(
            "old_token", "client123", "new_token"
        )

        assert result is False

    @pytest.mark.asyncio
    async def test_revoke_token_without_hint_deletes_both_rows(self):
        """Without a hint, both the refresh and access rows are deleted."""
        mock_storage = AsyncMock()
        mock_storage.delete_refresh_token.return_value = True
        mock_storage.delete_access_token.return_value = False

        service = OAuthService(mock_storage)
        result = await service.revoke_token("tok123")

        assert result is True
        mock_storage.delete_refresh_token.assert_called_once_with("tok123")
        mock_storage.delete_access_token.assert_called_once_with("tok123")

    @pytest.mark.asyncio
    async def test_revoke_token_access_hint_skips_refresh_row(self):
        """hint=access_token only deletes the access row."""
        mock_storage = AsyncMock()
        mock_storage.delete_access_token.return_value = True

        service = OAuthService(mock_storage)
        result = await service.revoke_token("tok123", "access_token")

        assert result is True
        mock_storage.delete_access_token.assert_called_once_with("tok123")
        mock_storage.delete_refresh_token.assert_not_called()

    @pytest.mark.asyncio
    async def test_revoke_token_refresh_hint_skips_access_row(self):
        """hint=refresh_token only deletes the refresh row."""
        mock_storage = AsyncMock()
        mock_storage.delete_refresh_token.return_value = True

        service = OAuthService(mock_storage)
        result = await service.revoke_token("tok123", "refresh_token")

        assert result is True
        mock_storage.delete_refresh_token.assert_called_once_with("tok123")
        mock_storage.delete_access_token.assert_not_called()

    @pytest.mark.asyncio
    async def test_revoke_token_unknown_token_returns_false(self):
        """An unknown token deletes nothing and reports False (not an error)."""
        mock_storage = AsyncMock()
        mock_storage.delete_refresh_token.return_value = False
        mock_storage.delete_access_token.return_value = False

        service = OAuthService(mock_storage)
        assert await service.revoke_token("nope") is False

    @pytest.mark.asyncio
    async def test_validate_refresh_token_valid(self):
        """Test validating valid refresh token."""
        mock_storage = AsyncMock()
        mock_storage.get_refresh_token.return_value = {
            "client_id": "client123",
            "expires_at": time.time() + 86400,  # Expires in 24 hours
        }

        service = OAuthService(mock_storage)
        result = await service.validate_refresh_token("refresh123")
        assert result is not None
        assert result["client_id"] == "client123"

    @pytest.mark.asyncio
    async def test_validate_refresh_token_expired(self):
        """Test validating expired refresh token."""
        mock_storage = AsyncMock()
        mock_storage.get_refresh_token.return_value = {
            "client_id": "client123",
            "expires_at": time.time() - 3600,  # Expired 1 hour ago
        }

        service = OAuthService(mock_storage)
        result = await service.validate_refresh_token("refresh123")
        assert result is None

    @pytest.mark.asyncio
    async def test_validate_refresh_token_not_found(self):
        """Test validating non-existent refresh token."""
        mock_storage = AsyncMock()
        mock_storage.get_refresh_token.return_value = None

        service = OAuthService(mock_storage)
        result = await service.validate_refresh_token("refresh123")
        assert result is None


class TestOAuthServiceIntegration:
    """Integration tests for OAuth service."""

    @pytest.mark.asyncio
    async def test_full_oauth_flow(self):
        """Test a complete OAuth flow through the service layer."""
        mock_storage = AsyncMock()

        # Setup storage responses
        mock_storage.get_client.return_value = {
            "id": "client123",
            "secret": hash_client_secret("secret123"),
            "name": "Test Client",
        }
        mock_storage.register_client.return_value = {
            "id": "client123",
            "secret": "secret123",
            "name": "Test Client",
            "redirect_uris": ["http://localhost:3000/callback"],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "scope": "read write",
            "created_at": time.time(),
        }
        mock_storage.store_authorization_code.return_value = True
        # First redemption succeeds, the second gets nothing (atomic delete).
        mock_storage.consume_authorization_code.side_effect = [
            {
                "client_id": "client123",
                "redirect_uri": "http://localhost:3000/callback",
                "scope": "read",
                "code_challenge": "challenge123",
                "code_challenge_method": "S256",
                "idp_token": None,
                "expires_at": time.time() + 600,
                "state": "state_123",
            },
            None,
        ]
        mock_storage.store_refresh_token.return_value = True

        service = OAuthService(mock_storage)

        with patch(
            "legifrance_mcp.src.oauth.service.generate_random_string"
        ) as mock_gen:
            mock_gen.side_effect = ["client123", "secret123", "code123"]

            # 1. Register client
            client = await service.register_client(
                "Test Client", ["http://localhost:3000/callback"]
            )
            assert client["client_id"] == "client123"

            # 2. Validate client
            validated_client = await service.validate_client("client123", "secret123")
            assert validated_client is not None

            # 3. Create authorization code
            auth_code = await service.create_authorization_code(
                "client123",
                "http://localhost:3000/callback",
                "read",
                "challenge123",
                "S256",
                "state_123",
            )
            assert auth_code == "code123"

            # 4. Consume authorization code (atomic fetch-and-delete)
            code_data = await service.consume_authorization_code("code123")
            assert code_data is not None
            assert code_data["client_id"] == "client123"
            # A second redemption gets nothing: the code is gone.
            assert await service.consume_authorization_code("code123") is None

            # 5. Persist the IdP refresh token for the refresh grant
            stored = await service.store_idp_refresh_token(
                "client123", "EXAMPLE_IDP_REFRESH_TOKEN", "read"  # notsecret
            )
            assert stored is True


class TestOAuthServiceEdgeCases:
    """Test OAuth service edge cases and error conditions."""

    @pytest.mark.asyncio
    async def test_consume_authorization_code_expired(self):
        """Expired codes are filtered by storage's atomic consume."""
        mock_storage = AsyncMock(spec=StorageService)
        # Storage's DELETE ... WHERE expires_at > NOW() returns no row for
        # expired codes, so the service sees None.
        mock_storage.consume_authorization_code.return_value = None

        oauth_service = OAuthService(mock_storage)
        result = await oauth_service.consume_authorization_code("expired_code")

        assert result is None
        mock_storage.consume_authorization_code.assert_called_once_with("expired_code")

    @pytest.mark.asyncio
    async def test_consume_authorization_code_not_found(self):
        """Test consuming a non-existent authorization code."""
        mock_storage = AsyncMock(spec=StorageService)
        mock_storage.consume_authorization_code.return_value = None

        oauth_service = OAuthService(mock_storage)
        result = await oauth_service.consume_authorization_code("nonexistent_code")

        assert result is None
        mock_storage.consume_authorization_code.assert_called_once_with(
            "nonexistent_code"
        )

    @pytest.mark.asyncio
    async def test_consume_authorization_code_storage_error(self):
        """Test consuming when the storage service fails."""
        mock_storage = AsyncMock(spec=StorageService)
        mock_storage.consume_authorization_code.side_effect = Exception(
            "Database connection error"
        )

        oauth_service = OAuthService(mock_storage)

        with pytest.raises(Exception, match="Database connection error"):
            await oauth_service.consume_authorization_code("test_code")

    @pytest.mark.asyncio
    async def test_validate_refresh_token_expired(self):
        """Test validation of expired refresh token."""
        mock_storage = AsyncMock(spec=StorageService)
        mock_storage.get_refresh_token.return_value = {
            "client_id": "test_client",
            "scope": "read",
            "expires_at": time.time() - 3600,  # Expired 1 hour ago
        }

        oauth_service = OAuthService(mock_storage)
        result = await oauth_service.validate_refresh_token("expired_refresh_token")

        assert result is None
        mock_storage.get_refresh_token.assert_called_once_with("expired_refresh_token")

    @pytest.mark.asyncio
    async def test_validate_refresh_token_missing_expiry(self):
        """Test validation of refresh token without expiry time (should not expire)."""
        mock_storage = AsyncMock(spec=StorageService)
        mock_storage.get_refresh_token.return_value = {
            "client_id": "test_client",
            "scope": "read",
            # No expires_at field
        }

        oauth_service = OAuthService(mock_storage)
        result = await oauth_service.validate_refresh_token("refresh_token_no_expiry")

        assert result is not None
        assert result["client_id"] == "test_client"
        assert result["scope"] == "read"

    @pytest.mark.asyncio
    async def test_validate_client_with_secret_mismatch(self):
        """Test client validation with mismatched secret."""
        mock_storage = AsyncMock(spec=StorageService)
        mock_storage.get_client.return_value = {
            "id": "test_client",
            "secret": "correct_secret",
            "name": "Test Client",
        }

        oauth_service = OAuthService(mock_storage)
        result = await oauth_service.validate_client("test_client", "wrong_secret")

        assert result is None
        mock_storage.get_client.assert_called_once_with("test_client")

    @pytest.mark.asyncio
    async def test_validate_client_no_secret_in_store(self):
        """Test client validation when stored client has no secret."""
        mock_storage = AsyncMock(spec=StorageService)
        mock_storage.get_client.return_value = {
            "id": "test_client",
            "name": "Test Client",
            # No secret field
        }

        oauth_service = OAuthService(mock_storage)
        result = await oauth_service.validate_client("test_client", "any_secret")

        assert result is not None
        assert result["id"] == "test_client"
        assert result["name"] == "Test Client"

    @pytest.mark.asyncio
    async def test_create_authorization_code_with_defaults(self):
        """Test creating authorization code with default values."""
        mock_storage = AsyncMock(spec=StorageService)
        mock_storage.store_authorization_code.return_value = True

        oauth_service = OAuthService(mock_storage)

        with patch(
            "legifrance_mcp.src.oauth.service.generate_random_string"
        ) as mock_gen:
            mock_gen.return_value = "generated_code"

            result = await oauth_service.create_authorization_code(
                client_id="test_client",
                redirect_uri="http://localhost:3000/callback",
                scope=None,  # Should default to "read"
                code_challenge="test_challenge",
                code_challenge_method="S256",
                state="state_123",
            )

            assert result == "generated_code"
            mock_storage.store_authorization_code.assert_called_once()
            stored_data = mock_storage.store_authorization_code.call_args[0][1]
            assert stored_data["scope"] == "read"

    @pytest.mark.asyncio
    async def test_register_client_storage_failure(self):
        """Test client registration when storage fails."""
        mock_storage = AsyncMock(spec=StorageService)
        mock_storage.register_client.return_value = None  # Storage failure

        oauth_service = OAuthService(mock_storage)

        with pytest.raises(RuntimeError, match="Failed to persist client registration"):
            await oauth_service.register_client(
                client_name="Test Client",
                redirect_uris=["http://localhost:3000/callback"],
            )

    @pytest.mark.asyncio
    async def test_register_client_returns_existing(self):
        """Re-registering an existing client_id rotates its secret.

        The deduplication happens atomically in storage (ON CONFLICT DO
        UPDATE), preserving client_id but replacing the stored secret
        hash; the service returns the freshly generated plaintext secret,
        never a previous one (which it cannot recover from the hash).
        """
        existing_row = {
            "id": "existing_client_id",
            "secret": hash_client_secret("old_secret_now_invalid"),
            "name": "Test Client",
            "redirect_uris": ["http://localhost:3000/callback"],
            "grant_types": ["authorization_code"],
            "response_types": ["code"],
            "scope": "read write",
            "created_at": time.time() - 86400,  # Created yesterday
        }

        mock_storage = AsyncMock(spec=StorageService)
        mock_storage.register_client.return_value = existing_row

        oauth_service = OAuthService(mock_storage)

        result = await oauth_service.register_client(
            client_name="Test Client", redirect_uris=["http://localhost:3000/callback"]
        )

        assert result["client_id"] == "existing_client_id"
        assert result["client_secret"] != "old_secret_now_invalid"
        persisted_secret = mock_storage.register_client.call_args[0][0]["secret"]
        assert verify_client_secret(result["client_secret"], persisted_secret)

    @pytest.mark.asyncio
    async def test_store_idp_refresh_token_storage_error(self):
        """Test that a storage error while persisting the IdP refresh token
        propagates to the caller."""
        mock_storage = AsyncMock(spec=StorageService)
        mock_storage.store_refresh_token.side_effect = Exception("Storage error")

        oauth_service = OAuthService(mock_storage)

        with pytest.raises(Exception, match="Storage error"):
            await oauth_service.store_idp_refresh_token("client", "token")


class TestOAuthServiceConcurrency:
    """Test OAuth service under concurrent access scenarios."""

    @pytest.mark.asyncio
    async def test_concurrent_authorization_code_redemption(self):
        """Concurrent redemptions of the same code: exactly one succeeds.

        The storage layer's atomic DELETE ... RETURNING is simulated here:
        the first caller gets the code data, every later caller gets None.
        """
        code_row = {
            "client_id": "test_client",
            "redirect_uri": "http://localhost:3000/callback",
            "scope": "read",
            "code_challenge": "challenge",
            "code_challenge_method": "S256",
            "idp_token": None,
            "expires_at": time.time() + 600,
            "state": None,
        }

        mock_storage = AsyncMock(spec=StorageService)
        consumed = False

        async def atomic_consume(code):
            nonlocal consumed
            await asyncio.sleep(0)  # force interleaving
            if consumed:
                return None
            consumed = True
            return code_row

        mock_storage.consume_authorization_code.side_effect = atomic_consume

        oauth_service = OAuthService(mock_storage)

        results = await asyncio.gather(
            *[oauth_service.consume_authorization_code("same_code") for _ in range(5)]
        )

        # Exactly one caller wins the race.
        assert sum(1 for result in results if result is not None) == 1
        winner = next(result for result in results if result is not None)
        assert winner["client_id"] == "test_client"

    @pytest.mark.asyncio
    async def test_concurrent_client_registration(self):
        """Concurrent registration of the same client converges on one row.

        Storage's ON CONFLICT deduplication is simulated: whichever
        registration inserts first wins, and every concurrent caller
        receives the winning row instead of a constraint error.
        """
        winner_row = {
            "id": "first_client_id",
            "secret": "first_secret",
            "name": "Test Client",
            "redirect_uris": ["http://localhost:3000/callback"],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "scope": "read write",
            "created_at": time.time(),
        }

        mock_storage = AsyncMock(spec=StorageService)

        async def atomic_register(data):
            await asyncio.sleep(0)  # force interleaving
            return winner_row

        mock_storage.register_client.side_effect = atomic_register

        oauth_service = OAuthService(mock_storage)

        results = await asyncio.gather(
            *[
                oauth_service.register_client(
                    client_name="Test Client",
                    redirect_uris=["http://localhost:3000/callback"],
                )
                for _ in range(3)
            ]
        )

        assert len(results) == 3
        # No constraint violations, no divergent clients: all callers get
        # the same winning client.
        assert all(result["client_id"] == "first_client_id" for result in results)


class TestUtilityFunctionsEdgeCases:
    """Test utility functions with edge cases."""

    def test_generate_random_string_zero_length(self):
        """Test generating random string with zero length."""
        result = generate_random_string(0)
        assert result == ""

    def test_generate_random_string_large_length(self):
        """Test generating random string with very large length."""
        result = generate_random_string(1000)
        assert len(result) == 1000
        # Ensure it contains only valid characters
        valid_chars = (
            "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
        )
        assert all(c in valid_chars for c in result)

    def test_base64url_encode_empty_bytes(self):
        """Test base64url encoding with empty bytes."""
        result = base64url_encode(b"")
        assert result == ""

    def test_base64url_encode_special_characters(self):
        """Test base64url encoding with special characters."""
        # Test data that would normally contain padding
        test_data = b"hello world!"
        result = base64url_encode(test_data)

        # Should not contain padding characters
        assert "=" not in result
        # Should not contain standard base64 characters that are URL-unsafe
        assert "+" not in result
        assert "/" not in result

    def test_verify_code_challenge_edge_cases(self):
        """Test PKCE code challenge verification with edge cases."""
        # Test with empty strings
        assert not verify_code_challenge("", "")

        # Test with None values (should handle gracefully)
        assert not verify_code_challenge(None, "challenge")
        assert not verify_code_challenge("verifier", None)

        # Test with invalid base64url
        assert not verify_code_challenge("verifier", "invalid_challenge_!@#")

        # Test with extremely long verifier
        long_verifier = "a" * 128  # Maximum allowed length
        expected_challenge = base64url_encode(
            hashlib.sha256(long_verifier.encode()).digest()
        )
        assert verify_code_challenge(long_verifier, expected_challenge)

    def test_verify_code_challenge_different_encodings(self):
        """Test PKCE verification with different string encodings."""
        # Test with Unicode characters
        unicode_verifier = "café_verifier_🔑"
        expected_challenge = base64url_encode(
            hashlib.sha256(unicode_verifier.encode("utf-8")).digest()
        )
        assert verify_code_challenge(unicode_verifier, expected_challenge)

    def test_verify_code_challenge_case_sensitivity(self):
        """Test that PKCE verification is case sensitive."""
        verifier = "TestVerifier123"
        challenge = base64url_encode(hashlib.sha256(verifier.encode()).digest())

        # Should work with exact match
        assert verify_code_challenge(verifier, challenge)

        # Should fail with different case
        assert not verify_code_challenge(verifier.lower(), challenge)
        assert not verify_code_challenge(verifier.upper(), challenge)
