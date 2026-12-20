import time
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock, patch

import pytest

from legifrance_mcp.src.storage.storage_service import StorageService


class TestStorageServiceInit:
    """Test StorageService initialization."""

    def test_init_default_values(self):
        """Test initialization with default values."""
        service = StorageService()

        assert service.host == "localhost"
        assert service.port == 5432
        assert service.database == "postgres"
        assert service.username == "postgres"
        assert service.password == ""
        assert service.pool_size == 10
        assert service.max_connections == 20
        assert service.pool is None

    def test_init_custom_values(self):
        """Test initialization with custom values."""
        service = StorageService(
            host="custom_host",
            port=5433,
            database="custom_db",
            username="custom_user",
            password="custom_pass",
            pool_size=5,
            max_connections=15,
        )

        assert service.host == "custom_host"
        assert service.port == 5433
        assert service.database == "custom_db"
        assert service.username == "custom_user"
        assert service.password == "custom_pass"
        assert service.pool_size == 5
        assert service.max_connections == 15


class TestStorageServiceConnection:
    """Test StorageService connection management."""

    @pytest.mark.asyncio
    async def test_connect_success(self):
        """Test successful database connection."""
        service = StorageService()
        mock_pool = AsyncMock()

        async def mock_create_pool(*args, **kwargs):
            return mock_pool

        with patch(
            "legifrance_mcp.src.storage.storage_service.asyncpg.create_pool",
            side_effect=mock_create_pool,
        ) as mock_create:
            with patch.object(
                service, "_create_table", new_callable=AsyncMock
            ) as mock_create_table:
                with patch.object(
                    service, "purge_expired", new_callable=AsyncMock
                ) as mock_purge:
                    await service.connect()

                    mock_create.assert_called_once()
                    mock_create_table.assert_called_once()
                    mock_purge.assert_called_once()
                    assert service.pool == mock_pool

    @pytest.mark.asyncio
    async def test_connect_failure(self):
        """Test database connection failure."""
        service = StorageService()

        with patch(
            "legifrance_mcp.src.storage.storage_service.asyncpg.create_pool",
            side_effect=Exception("Connection failed"),
        ):
            with pytest.raises(ConnectionError, match="PostgreSQL connection failed"):
                await service.connect()

    @pytest.mark.asyncio
    async def test_disconnect(self):
        """Test database disconnection."""
        service = StorageService()
        mock_pool = AsyncMock()
        service.pool = mock_pool

        await service.disconnect()

        mock_pool.close.assert_called_once()
        assert service.pool is None

    @pytest.mark.asyncio
    async def test_disconnect_no_pool(self):
        """Test disconnection when no pool exists."""
        service = StorageService()
        # Should not raise exception
        await service.disconnect()

    @pytest.mark.asyncio
    async def test_is_healthy_with_pool(self):
        """Test health check with active pool."""
        service = StorageService()
        mock_conn = AsyncMock()
        mock_pool = AsyncMock()

        # Create a proper async context manager mock
        class AsyncContextManagerMock:
            def __init__(self, return_value):
                self.return_value = return_value

            async def __aenter__(self):
                return self.return_value

            async def __aexit__(self, exc_type, exc_val, exc_tb):
                return None

        def acquire():
            return AsyncContextManagerMock(mock_conn)

        mock_pool.acquire = acquire

        service.pool = mock_pool

        result = await service.is_healthy()

        assert result is True
        mock_conn.execute.assert_called_once_with("SELECT 1")

    @pytest.mark.asyncio
    async def test_is_healthy_no_pool(self):
        """Test health check without pool."""
        service = StorageService()

        result = await service.is_healthy()
        assert result is False

    @pytest.mark.asyncio
    async def test_is_healthy_exception(self):
        """Test health check with exception."""
        service = StorageService()
        mock_conn = AsyncMock()
        mock_conn.execute.side_effect = Exception("Query failed")
        mock_pool = AsyncMock()

        class AsyncContextManagerMock:
            def __init__(self, return_value):
                self.return_value = return_value

            async def __aenter__(self):
                return self.return_value

            async def __aexit__(self, exc_type, exc_val, exc_tb):
                return None

        def acquire():
            return AsyncContextManagerMock(mock_conn)

        mock_pool.acquire = acquire
        service.pool = mock_pool

        result = await service.is_healthy()
        assert result is False


class TestStorageServiceTables:
    """Test table creation and management."""

    @pytest.mark.asyncio
    async def test_create_table_success(self):
        """Test successful table creation."""
        service = StorageService()
        mock_conn = AsyncMock()
        mock_pool = AsyncMock()

        class AsyncContextManagerMock:
            def __init__(self, return_value):
                self.return_value = return_value

            async def __aenter__(self):
                return self.return_value

            async def __aexit__(self, exc_type, exc_val, exc_tb):
                return None

        def acquire():
            return AsyncContextManagerMock(mock_conn)

        mock_pool.acquire = acquire
        service.pool = mock_pool

        await service._create_table()

        # Should call execute multiple times for table and index creation
        assert mock_conn.execute.call_count >= 4  # 4 tables + indexes

    @pytest.mark.asyncio
    async def test_create_table_no_pool(self):
        """Test table creation without pool."""
        service = StorageService()

        with pytest.raises(RuntimeError, match="Not connected to PostgreSQL"):
            await service._create_table()


class TestStorageServiceStatus:
    """Test storage service status."""

    @pytest.mark.asyncio
    async def test_get_status_healthy(self):
        """Test getting status when healthy."""
        service = StorageService("test_host", 5433, "test_db")
        mock_pool = Mock()
        mock_pool.get_size.return_value = 5
        service.pool = mock_pool

        with patch.object(service, "is_healthy", return_value=True):
            result = await service.get_status()

            assert result["type"] == "postgresql"
            assert result["healthy"] is True
            assert result["host"] == "test_host"
            assert result["port"] == 5433
            assert result["database"] == "test_db"
            assert result["pool_size"] == 5
            assert result["pool_max_size"] == 20

    @pytest.mark.asyncio
    async def test_get_status_unhealthy(self):
        """Test getting status when unhealthy."""
        service = StorageService()

        with patch.object(service, "is_healthy", return_value=False):
            result = await service.get_status()

            assert result["type"] == "postgresql"
            assert result["healthy"] is False

    @pytest.mark.asyncio
    async def test_get_status_exception(self):
        """Test getting status with exception."""
        service = StorageService()

        with patch.object(service, "is_healthy", side_effect=Exception("Status error")):
            result = await service.get_status()

            assert result["type"] == "postgresql"
            assert result["healthy"] is False
            assert "Status error" in result["error"]


class TestClientMethods:
    """Test OAuth client methods."""

    @pytest.mark.asyncio
    async def test_get_client_by_name_and_redirect_uris_found(self):
        """Test finding client by name and redirect URIs."""
        service = StorageService()
        mock_conn = AsyncMock()
        mock_result = {
            "client_id": "client123",
            "client_secret": "secret123",
            "client_name": "Test Client",
            "redirect_uris": '["http://localhost:3000"]',
            "grant_types": '["authorization_code"]',
            "response_types": '["code"]',
            "scope": "read write",
            "created_at": datetime.now(timezone.utc),
        }
        mock_conn.fetchrow.return_value = mock_result
        mock_pool = AsyncMock()

        class AsyncContextManagerMock:
            def __init__(self, return_value):
                self.return_value = return_value

            async def __aenter__(self):
                return self.return_value

            async def __aexit__(self, exc_type, exc_val, exc_tb):
                return None

        def acquire():
            return AsyncContextManagerMock(mock_conn)

        mock_pool.acquire = acquire
        service.pool = mock_pool

        result = await service.get_client_by_name_and_redirect_uris(
            "Test Client", ["http://localhost:3000"]
        )

        assert result is not None
        assert result["id"] == "client123"
        assert result["name"] == "Test Client"
        assert result["redirect_uris"] == ["http://localhost:3000"]

    @pytest.mark.asyncio
    async def test_get_client_by_name_and_redirect_uris_not_found(self):
        """Test not finding client by name and redirect URIs."""
        service = StorageService()
        mock_conn = AsyncMock()
        mock_conn.fetchrow.return_value = None
        mock_pool = AsyncMock()

        class AsyncContextManagerMock:
            def __init__(self, return_value):
                self.return_value = return_value

            async def __aenter__(self):
                return self.return_value

            async def __aexit__(self, exc_type, exc_val, exc_tb):
                return None

        def acquire():
            return AsyncContextManagerMock(mock_conn)

        mock_pool.acquire = acquire
        service.pool = mock_pool

        result = await service.get_client_by_name_and_redirect_uris(
            "Non-existent Client", ["http://localhost:3000"]
        )

        assert result is None

    @pytest.mark.asyncio
    async def test_get_client_by_name_and_redirect_uris_no_pool(self):
        """Test finding client without pool."""
        service = StorageService()

        result = await service.get_client_by_name_and_redirect_uris(
            "Test Client", ["http://localhost:3000"]
        )

        assert result is None

    @pytest.mark.asyncio
    async def test_get_client_by_name_and_redirect_uris_exception(self):
        """Test finding client with exception."""
        service = StorageService()
        mock_conn = AsyncMock()
        mock_conn.fetchrow.side_effect = Exception("Query error")
        mock_pool = AsyncMock()

        class AsyncContextManagerMock:
            def __init__(self, return_value):
                self.return_value = return_value

            async def __aenter__(self):
                return self.return_value

            async def __aexit__(self, exc_type, exc_val, exc_tb):
                return None

        def acquire():
            return AsyncContextManagerMock(mock_conn)

        mock_pool.acquire = acquire
        service.pool = mock_pool

        result = await service.get_client_by_name_and_redirect_uris(
            "Test Client", ["http://localhost:3000"]
        )

        assert result is None

    @pytest.mark.asyncio
    async def test_store_client_success(self):
        """Test successful client storage."""
        service = StorageService()
        mock_conn = AsyncMock()
        mock_pool = AsyncMock()

        class AsyncContextManagerMock:
            def __init__(self, return_value):
                self.return_value = return_value

            async def __aenter__(self):
                return self.return_value

            async def __aexit__(self, exc_type, exc_val, exc_tb):
                return None

        def acquire():
            return AsyncContextManagerMock(mock_conn)

        mock_pool.acquire = acquire
        service.pool = mock_pool

        client_data = {
            "id": "client123",
            "secret": "secret123",
            "name": "Test Client",
            "redirect_uris": ["http://localhost:3000"],
            "grant_types": ["authorization_code"],
            "response_types": ["code"],
            "scope": "read write",
        }

        result = await service.store_client(client_data)

        assert result is True
        mock_conn.execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_store_client_no_pool(self):
        """Test client storage without pool."""
        service = StorageService()

        client_data = {"id": "client123", "secret": "secret123"}
        result = await service.store_client(client_data)

        assert result is False

    @pytest.mark.asyncio
    async def test_store_client_exception(self):
        """Test client storage with exception."""
        service = StorageService()
        mock_conn = AsyncMock()
        mock_conn.execute.side_effect = Exception("Insert error")
        mock_pool = AsyncMock()

        class AsyncContextManagerMock:
            def __init__(self, return_value):
                self.return_value = return_value

            async def __aenter__(self):
                return self.return_value

            async def __aexit__(self, exc_type, exc_val, exc_tb):
                return None

        def acquire():
            return AsyncContextManagerMock(mock_conn)

        mock_pool.acquire = acquire
        service.pool = mock_pool

        client_data = {"id": "client123", "secret": "secret123"}
        result = await service.store_client(client_data)

        assert result is False

    @pytest.mark.asyncio
    async def test_get_client_success(self):
        """Test successful client retrieval."""
        service = StorageService()
        mock_conn = AsyncMock()
        mock_result = {
            "client_id": "client123",
            "client_secret": "secret123",
            "client_name": "Test Client",
            "redirect_uris": '["http://localhost:3000"]',
            "grant_types": '["authorization_code"]',
            "response_types": '["code"]',
            "scope": "read write",
            "created_at": datetime.now(timezone.utc),
        }
        mock_conn.fetchrow.return_value = mock_result
        mock_pool = AsyncMock()

        class AsyncContextManagerMock:
            def __init__(self, return_value):
                self.return_value = return_value

            async def __aenter__(self):
                return self.return_value

            async def __aexit__(self, exc_type, exc_val, exc_tb):
                return None

        def acquire():
            return AsyncContextManagerMock(mock_conn)

        mock_pool.acquire = acquire
        service.pool = mock_pool

        result = await service.get_client("client123")

        assert result is not None
        assert result["id"] == "client123"
        assert result["name"] == "Test Client"

    @pytest.mark.asyncio
    async def test_get_client_not_found(self):
        """Test client retrieval when not found."""
        service = StorageService()
        mock_conn = AsyncMock()
        mock_conn.fetchrow.return_value = None
        mock_pool = AsyncMock()

        class AsyncContextManagerMock:
            def __init__(self, return_value):
                self.return_value = return_value

            async def __aenter__(self):
                return self.return_value

            async def __aexit__(self, exc_type, exc_val, exc_tb):
                return None

        def acquire():
            return AsyncContextManagerMock(mock_conn)

        mock_pool.acquire = acquire
        service.pool = mock_pool

        result = await service.get_client("client123")

        assert result is None


class TestAuthorizationCodeMethods:
    """Test authorization code methods."""

    @pytest.mark.asyncio
    async def test_store_authorization_code_success(self):
        """Test successful authorization code storage."""
        service = StorageService()
        mock_conn = AsyncMock()
        mock_pool = AsyncMock()

        class AsyncContextManagerMock:
            def __init__(self, return_value):
                self.return_value = return_value

            async def __aenter__(self):
                return self.return_value

            async def __aexit__(self, exc_type, exc_val, exc_tb):
                return None

        def acquire():
            return AsyncContextManagerMock(mock_conn)

        mock_pool.acquire = acquire
        service.pool = mock_pool

        code_data = {
            "client_id": "client123",
            "redirect_uri": "http://localhost:3000/callback",
            "scope": "read",
            "code_challenge": "challenge123",
            "code_challenge_method": "S256",
            "expires_at": time.time() + 600,
            "state": "state_123",
        }

        result = await service.store_authorization_code("code123", code_data)

        assert result is True
        mock_conn.execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_get_authorization_code_success(self):
        """Test successful authorization code retrieval."""
        service = StorageService()
        mock_conn = AsyncMock()
        mock_result = {
            "code": "code123",
            "client_id": "client123",
            "redirect_uri": "http://localhost:3000/callback",
            "scope": "read",
            "code_challenge": "challenge123",
            "code_challenge_method": "S256",
            "idp_token": '{"access_token": "token123"}',
            "expires_at": datetime.now(timezone.utc),
            "state": "state_123",
        }
        mock_conn.fetchrow.return_value = mock_result
        mock_pool = AsyncMock()

        class AsyncContextManagerMock:
            def __init__(self, return_value):
                self.return_value = return_value

            async def __aenter__(self):
                return self.return_value

            async def __aexit__(self, exc_type, exc_val, exc_tb):
                return None

        def acquire():
            return AsyncContextManagerMock(mock_conn)

        mock_pool.acquire = acquire
        service.pool = mock_pool

        result = await service.get_authorization_code("code123")

        assert result is not None
        assert result["client_id"] == "client123"
        assert result["idp_token"]["access_token"] == "token123"

    @pytest.mark.asyncio
    async def test_get_authorization_code_no_idp_token(self):
        """Test authorization code retrieval without an IdP token."""
        service = StorageService()
        mock_conn = AsyncMock()
        mock_result = {
            "code": "code123",
            "client_id": "client123",
            "redirect_uri": "http://localhost:3000/callback",
            "scope": "read",
            "code_challenge": "challenge123",
            "code_challenge_method": "S256",
            "idp_token": None,
            "expires_at": datetime.now(timezone.utc),
            "state": "state_123",
        }
        mock_conn.fetchrow.return_value = mock_result
        mock_pool = AsyncMock()

        class AsyncContextManagerMock:
            def __init__(self, return_value):
                self.return_value = return_value

            async def __aenter__(self):
                return self.return_value

            async def __aexit__(self, exc_type, exc_val, exc_tb):
                return None

        def acquire():
            return AsyncContextManagerMock(mock_conn)

        mock_pool.acquire = acquire
        service.pool = mock_pool

        result = await service.get_authorization_code("code123")

        assert result is not None
        assert result["client_id"] == "client123"
        assert result["idp_token"] is None

    @pytest.mark.asyncio
    async def test_update_authorization_code_token_success(self):
        """Test successful authorization code token update."""
        service = StorageService()
        mock_conn = AsyncMock()
        mock_pool = AsyncMock()

        class AsyncContextManagerMock:
            def __init__(self, return_value):
                self.return_value = return_value

            async def __aenter__(self):
                return self.return_value

            async def __aexit__(self, exc_type, exc_val, exc_tb):
                return None

        def acquire():
            return AsyncContextManagerMock(mock_conn)

        mock_pool.acquire = acquire
        service.pool = mock_pool

        idp_token = {"access_token": "token123", "refresh_token": "refresh123"}

        result = await service.update_authorization_code_token("code123", idp_token)

        assert result is True
        mock_conn.execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_delete_authorization_code_success(self):
        """Test successful authorization code deletion."""
        service = StorageService()
        mock_conn = AsyncMock()
        mock_conn.execute.return_value = "DELETE 1"
        mock_pool = AsyncMock()

        class AsyncContextManagerMock:
            def __init__(self, return_value):
                self.return_value = return_value

            async def __aenter__(self):
                return self.return_value

            async def __aexit__(self, exc_type, exc_val, exc_tb):
                return None

        def acquire():
            return AsyncContextManagerMock(mock_conn)

        mock_pool.acquire = acquire
        service.pool = mock_pool

        result = await service.delete_authorization_code("code123")

        assert result is True
        mock_conn.execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_delete_authorization_code_not_found(self):
        """Test authorization code deletion when not found."""
        service = StorageService()
        mock_conn = AsyncMock()
        mock_conn.execute.return_value = "DELETE 0"
        mock_pool = AsyncMock()

        class AsyncContextManagerMock:
            def __init__(self, return_value):
                self.return_value = return_value

            async def __aenter__(self):
                return self.return_value

            async def __aexit__(self, exc_type, exc_val, exc_tb):
                return None

        def acquire():
            return AsyncContextManagerMock(mock_conn)

        mock_pool.acquire = acquire
        service.pool = mock_pool

        result = await service.delete_authorization_code("code123")

        assert result is False


class TestAccessTokenMethods:
    """Test access token methods."""

    @pytest.mark.asyncio
    async def test_store_access_token_success(self):
        """Test successful access token storage."""
        service = StorageService()
        mock_conn = AsyncMock()
        mock_pool = AsyncMock()

        class AsyncContextManagerMock:
            def __init__(self, return_value):
                self.return_value = return_value

            async def __aenter__(self):
                return self.return_value

            async def __aexit__(self, exc_type, exc_val, exc_tb):
                return None

        def acquire():
            return AsyncContextManagerMock(mock_conn)

        mock_pool.acquire = acquire
        service.pool = mock_pool

        token_data = {
            "client_id": "client123",
            "scope": "read write",
            "expires_at": time.time() + 3600,
        }

        result = await service.store_access_token("token123", token_data)

        assert result is True
        mock_conn.execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_get_access_token_success(self):
        """Test successful access token retrieval."""
        service = StorageService()
        mock_conn = AsyncMock()
        mock_result = {
            "token": "token123",
            "client_id": "client123",
            "scope": "read write",
            "token_type": "Bearer",
            "expires_at": datetime.now(timezone.utc),
        }
        mock_conn.fetchrow.return_value = mock_result
        mock_pool = AsyncMock()

        class AsyncContextManagerMock:
            def __init__(self, return_value):
                self.return_value = return_value

            async def __aenter__(self):
                return self.return_value

            async def __aexit__(self, exc_type, exc_val, exc_tb):
                return None

        def acquire():
            return AsyncContextManagerMock(mock_conn)

        mock_pool.acquire = acquire
        service.pool = mock_pool

        result = await service.get_access_token("token123")

        assert result is not None
        assert result["client_id"] == "client123"
        assert result["token_type"] == "Bearer"

    @pytest.mark.asyncio
    async def test_delete_access_token_success(self):
        """Test successful access token deletion."""
        service = StorageService()
        mock_conn = AsyncMock()
        mock_conn.execute.return_value = "DELETE 1"
        mock_pool = AsyncMock()

        class AsyncContextManagerMock:
            def __init__(self, return_value):
                self.return_value = return_value

            async def __aenter__(self):
                return self.return_value

            async def __aexit__(self, exc_type, exc_val, exc_tb):
                return None

        def acquire():
            return AsyncContextManagerMock(mock_conn)

        mock_pool.acquire = acquire
        service.pool = mock_pool

        result = await service.delete_access_token("token123")

        assert result is True
        mock_conn.execute.assert_called_once()


class TestRefreshTokenMethods:
    """Test refresh token methods."""

    @pytest.mark.asyncio
    async def test_store_refresh_token_success(self):
        """Test successful refresh token storage."""
        service = StorageService()
        mock_conn = AsyncMock()
        mock_pool = AsyncMock()

        class AsyncContextManagerMock:
            def __init__(self, return_value):
                self.return_value = return_value

            async def __aenter__(self):
                return self.return_value

            async def __aexit__(self, exc_type, exc_val, exc_tb):
                return None

        def acquire():
            return AsyncContextManagerMock(mock_conn)

        mock_pool.acquire = acquire
        service.pool = mock_pool

        token_data = {
            "client_id": "client123",
            "access_token": "access123",
            "scope": "read write",
            "expires_at": time.time() + 86400,
        }

        result = await service.store_refresh_token("refresh123", token_data)

        assert result is True
        mock_conn.execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_get_refresh_token_success(self):
        """Test successful refresh token retrieval."""
        service = StorageService()
        mock_conn = AsyncMock()
        mock_result = {
            "token": "refresh123",
            "client_id": "client123",
            "access_token": "access123",
            "scope": "read write",
            "expires_at": datetime.now(timezone.utc),
            "idp_refresh_token": "EXAMPLE_IDP_REFRESH_TOKEN",  # notsecret
        }
        mock_conn.fetchrow.return_value = mock_result
        mock_pool = AsyncMock()

        class AsyncContextManagerMock:
            def __init__(self, return_value):
                self.return_value = return_value

            async def __aenter__(self):
                return self.return_value

            async def __aexit__(self, exc_type, exc_val, exc_tb):
                return None

        def acquire():
            return AsyncContextManagerMock(mock_conn)

        mock_pool.acquire = acquire
        service.pool = mock_pool

        result = await service.get_refresh_token("refresh123")

        assert result is not None
        assert result["client_id"] == "client123"
        assert result["access_token"] == "access123"
        assert result["idp_refresh_token"] == "EXAMPLE_IDP_REFRESH_TOKEN"  # notsecret

    @pytest.mark.asyncio
    async def test_delete_refresh_token_success(self):
        """Test successful refresh token deletion."""
        service = StorageService()
        mock_conn = AsyncMock()
        mock_conn.execute.return_value = "DELETE 1"
        mock_pool = AsyncMock()

        class AsyncContextManagerMock:
            def __init__(self, return_value):
                self.return_value = return_value

            async def __aenter__(self):
                return self.return_value

            async def __aexit__(self, exc_type, exc_val, exc_tb):
                return None

        def acquire():
            return AsyncContextManagerMock(mock_conn)

        mock_pool.acquire = acquire
        service.pool = mock_pool

        result = await service.delete_refresh_token("refresh123")

        assert result is True
        mock_conn.execute.assert_called_once()


class TestStorageServiceIntegrityAndPurge:
    """Regression tests for the OAuth storage integrity fixes (#27).

    Covers the atomic code consumption (single DELETE ... RETURNING),
    the insert-or-fetch client registration, the refresh-token upsert
    with the IdP linkage column, and the expired-row purge.
    """

    @staticmethod
    def _service_with_pool():
        service = StorageService()
        mock_conn = AsyncMock()
        mock_pool = AsyncMock()
        mock_pool.acquire = lambda: _ContextManagerMock(mock_conn)
        service.pool = mock_pool
        # Pretend a purge just ran so the lazy purge in the read paths
        # does not add noise to the assertions below.
        service._last_purge = time.monotonic()
        return service, mock_conn

    @staticmethod
    def _code_row(idp_token=None):
        return {
            "client_id": "client123",
            "redirect_uri": "http://localhost:3000/callback",
            "scope": "read",
            "code_challenge": "challenge123",
            "code_challenge_method": "S256",
            "idp_token": idp_token,
            "expires_at": datetime.now(timezone.utc) + timedelta(seconds=600),
            "state": "state_123",
        }

    def test_canonical_uris_are_order_independent(self):
        """JSONB preserves array order; serialization must sort first."""
        a = StorageService._canonical_uris(["https://b/cb", "https://a/cb"])
        b = StorageService._canonical_uris(["https://a/cb", "https://b/cb"])
        assert a == b
        assert a == '["https://a/cb", "https://b/cb"]'

    @pytest.mark.asyncio
    async def test_consume_authorization_code_success(self):
        """A live code is returned by the single atomic DELETE ... RETURNING."""
        service, mock_conn = self._service_with_pool()
        mock_conn.fetchrow.return_value = self._code_row()

        result = await service.consume_authorization_code("code123")

        assert result is not None
        assert result["client_id"] == "client123"
        assert result["state"] == "state_123"
        # Exactly one round trip: fetch-and-delete in a single statement.
        mock_conn.fetchrow.assert_called_once()
        sql = mock_conn.fetchrow.call_args[0][0]
        assert "DELETE FROM oauth_authorization_codes" in sql
        assert "RETURNING" in sql
        assert "expires_at > NOW()" in sql

    @pytest.mark.asyncio
    async def test_consume_authorization_code_already_consumed(self):
        """A second redemption of the same code gets nothing."""
        service, mock_conn = self._service_with_pool()
        mock_conn.fetchrow.return_value = None

        assert await service.consume_authorization_code("code123") is None

    @pytest.mark.asyncio
    async def test_consume_authorization_code_without_idp_token(self):
        """idp_token None is passed through, not parsed."""
        service, mock_conn = self._service_with_pool()
        mock_conn.fetchrow.return_value = self._code_row(idp_token=None)

        result = await service.consume_authorization_code("code123")

        assert result is not None
        assert result["idp_token"] is None

    @pytest.mark.asyncio
    async def test_register_client_success(self):
        """INSERT ... ON CONFLICT DO UPDATE ... RETURNING yields the row."""
        service, mock_conn = self._service_with_pool()
        mock_conn.fetchrow.return_value = {
            "client_id": "client123",
            "client_secret": "hashed-secret",
            "client_name": "Test Client",
            "redirect_uris": '["http://localhost:3000/callback"]',
            "grant_types": '["authorization_code"]',
            "response_types": '["code"]',
            "scope": "read",
            "created_at": datetime.now(timezone.utc),
        }

        client_data = {
            "id": "client123",
            "secret": "hashed-secret",
            "name": "Test Client",
            "redirect_uris": ["http://localhost:3000/callback"],
            "grant_types": ["authorization_code"],
            "response_types": ["code"],
            "scope": "read",
        }

        result = await service.register_client(client_data)

        assert result is not None
        assert result["id"] == "client123"
        assert result["redirect_uris"] == ["http://localhost:3000/callback"]
        # One statement: insert-or-rotate, no separate check-then-insert.
        assert mock_conn.fetchrow.call_count == 1
        sql = mock_conn.fetchrow.call_args[0][0]
        assert "ON CONFLICT" in sql
        assert "DO UPDATE" in sql
        assert "RETURNING" in sql

    @pytest.mark.asyncio
    async def test_register_client_conflict_rotates_existing_row(self):
        """Re-registering the same name + redirect URIs rotates that row's secret.

        The UPSERT resolves a name/redirect-URI collision in one round
        trip (no check-then-insert race, no separate re-fetch): the
        existing client_id is kept but client_secret is overwritten with
        the newly generated one.
        """
        service, mock_conn = self._service_with_pool()
        updated_row = {
            "client_id": "existing123",
            "client_secret": "new-hashed-secret",
            "client_name": "Test Client",
            "redirect_uris": '["http://localhost:3000/callback"]',
            "grant_types": '["authorization_code"]',
            "response_types": '["code"]',
            "scope": "read",
            "created_at": datetime.now(timezone.utc),
        }
        mock_conn.fetchrow.return_value = updated_row

        result = await service.register_client(
            {
                "id": "new123",
                "secret": "new-hashed-secret",
                "name": "Test Client",
                "redirect_uris": ["http://localhost:3000/callback"],
                "grant_types": ["authorization_code"],
                "response_types": ["code"],
                "scope": "read",
            }
        )

        assert result is not None
        assert result["id"] == "existing123"
        assert result["secret"] == "new-hashed-secret"
        assert mock_conn.fetchrow.call_count == 1

    @pytest.mark.asyncio
    async def test_register_client_returns_none_when_row_missing(self):
        """If the upsert statement itself yields no row, report failure."""
        service, mock_conn = self._service_with_pool()
        mock_conn.fetchrow.return_value = None

        result = await service.register_client(
            {
                "id": "client123",
                "secret": "secret",
                "name": "Test Client",
                "redirect_uris": ["http://localhost:3000/callback"],
                "grant_types": ["authorization_code"],
                "response_types": ["code"],
                "scope": "read",
            }
        )

        assert result is None

    @pytest.mark.asyncio
    async def test_store_refresh_token_upserts_and_links_idp_token(self):
        """Re-storing a token updates in place; the IdP linkage is stored."""
        service, mock_conn = self._service_with_pool()

        assert (
            await service.store_refresh_token(
                "refresh123",
                {
                    "client_id": "client123",
                    "access_token": "access123",
                    "scope": "read",
                    "expires_at": time.time() + 3600,
                    "idp_refresh_token": "EXAMPLE_IDP_REFRESH_TOKEN",  # notsecret
                },
            )
            is True
        )

        sql, *args = mock_conn.execute.call_args[0]
        # Upsert: a re-store must never PK-violate.
        assert "ON CONFLICT (token) DO UPDATE" in sql
        # (token, client_id, access_token, scope, expires_at, idp_refresh)
        assert args[5] == "EXAMPLE_IDP_REFRESH_TOKEN"  # notsecret

    @pytest.mark.asyncio
    async def test_purge_expired_counts_deleted_rows(self):
        """purge_expired returns the per-table deleted-row counts."""
        service, mock_conn = self._service_with_pool()
        mock_conn.execute.side_effect = ["DELETE 2", "DELETE 0", "DELETE 1"]

        counts = await service.purge_expired()

        assert counts == {
            "authorization_codes": 2,
            "access_tokens": 0,
            "refresh_tokens": 1,
        }
        assert mock_conn.execute.call_count == 3

    @pytest.mark.asyncio
    async def test_purge_expired_no_pool(self):
        """Without a pool the purge reports zeros instead of failing."""
        service = StorageService()
        service.pool = None

        assert await service.purge_expired() == {
            "authorization_codes": 0,
            "access_tokens": 0,
            "refresh_tokens": 0,
        }

    def test_deleted_row_count_parsing(self):
        """Status strings are parsed defensively."""
        assert StorageService._deleted_row_count("DELETE 3") == 3
        assert StorageService._deleted_row_count("DELETE 0") == 0
        assert StorageService._deleted_row_count(None) == 0
        assert StorageService._deleted_row_count("") == 0
        assert StorageService._deleted_row_count(object()) == 0

    @pytest.mark.asyncio
    async def test_purge_expired_if_stale_runs_once_per_interval(self):
        """The lazy purge is interval-gated and re-arms after the window."""
        service = StorageService()
        service.pool = AsyncMock()

        with patch.object(
            service, "purge_expired", new_callable=AsyncMock
        ) as mock_purge:
            mock_purge.return_value = {
                "authorization_codes": 0,
                "access_tokens": 0,
                "refresh_tokens": 0,
            }

            # First call: never purged before, so it runs.
            await service.purge_expired_if_stale()
            assert mock_purge.call_count == 1

            # Immediately after: within the interval, so it skips.
            await service.purge_expired_if_stale()
            await service.purge_expired_if_stale()
            assert mock_purge.call_count == 1

            # Backdate past the interval: it runs again.
            service._last_purge -= service.PURGE_INTERVAL_SECONDS + 1
            await service.purge_expired_if_stale()
            assert mock_purge.call_count == 2

    @pytest.mark.asyncio
    async def test_purge_expired_if_stale_swallows_errors(self):
        """A failed purge must never break the read that triggered it."""
        service = StorageService()
        service.pool = AsyncMock()

        with patch.object(
            service, "purge_expired", new_callable=AsyncMock
        ) as mock_purge:
            mock_purge.side_effect = RuntimeError("db error")
            # Must not raise.
            await service.purge_expired_if_stale()

    @pytest.mark.asyncio
    async def test_create_table_runs_idempotent_migrations(self):
        """Existing databases get their columns renamed to the IdP names
        and lose the stale FK; fresh schemas are left alone."""
        service = StorageService()
        mock_conn = AsyncMock()
        mock_pool = AsyncMock()
        mock_pool.acquire = lambda: _ContextManagerMock(mock_conn)
        service.pool = mock_pool

        await service._create_table()

        executed = [call[0][0] for call in mock_conn.execute.call_args_list]
        joined = "\n".join(executed)
        assert "RENAME COLUMN snowflake_token TO idp_token" in joined
        assert "RENAME COLUMN snowflake_refresh_token" in joined
        assert "ADD COLUMN idp_refresh_token VARCHAR(255)" in joined
        assert (
            "DROP CONSTRAINT IF EXISTS oauth_refresh_tokens_access_token_fkey" in joined
        )


class TestStorageServiceIntegration:
    """Integration tests for StorageService."""

    @pytest.mark.asyncio
    async def test_full_oauth_storage_flow(self):
        """Test a complete OAuth storage flow."""
        service = StorageService()

        # Mock database interactions
        mock_conn = AsyncMock()
        mock_pool = AsyncMock()

        class AsyncContextManagerMock:
            def __init__(self, return_value):
                self.return_value = return_value

            async def __aenter__(self):
                return self.return_value

            async def __aexit__(self, exc_type, exc_val, exc_tb):
                return None

        def acquire():
            return AsyncContextManagerMock(mock_conn)

        mock_pool.acquire = acquire
        service.pool = mock_pool

        # Setup different responses for different operations
        def mock_fetchrow_side_effect(*args):
            query = args[0]
            if "oauth_clients" in query and "WHERE client_id" in query:
                # This is a get_client call
                return {
                    "client_id": "client123",
                    "client_secret": "secret123",
                    "client_name": "Test Client",
                    "redirect_uris": '["http://localhost:3000"]',
                    "grant_types": '["authorization_code"]',
                    "response_types": '["code"]',
                    "scope": "read write",
                    "created_at": datetime.now(timezone.utc),
                }
            elif (
                "oauth_clients" in query
                and "client_name" in query
                and "redirect_uris" in query
            ):
                # This is a get_client_by_name_and_redirect_uris call
                return None  # No existing client
            elif "oauth_authorization_codes" in query:
                return {
                    "client_id": "client123",
                    "redirect_uri": "http://localhost:3000",
                    "scope": "read",
                    "code_challenge": "challenge123",
                    "code_challenge_method": "S256",
                    "idp_token": None,
                    "expires_at": datetime.now(timezone.utc),
                    "state": "test_state_123",
                }
            return None

        mock_conn.fetchrow.side_effect = mock_fetchrow_side_effect
        mock_conn.execute.return_value = "DELETE 1"

        # Test client operations
        client_data = {
            "id": "client123",
            "secret": "secret123",
            "name": "Test Client",
            "redirect_uris": ["http://localhost:3000"],
            "grant_types": ["authorization_code"],
            "response_types": ["code"],
            "scope": "read write",
        }

        # Store client
        result = await service.store_client(client_data)
        assert result is True

        # Get client
        client = await service.get_client("client123")
        assert client is not None
        assert client["id"] == "client123"

        # Test authorization code operations
        code_data = {
            "client_id": "client123",
            "redirect_uri": "http://localhost:3000",
            "scope": "read",
            "code_challenge": "challenge123",
            "code_challenge_method": "S256",
            "expires_at": time.time() + 600,
            "state": "test_state_123",
        }

        # Store authorization code
        result = await service.store_authorization_code("code123", code_data)
        assert result is True

        # Get authorization code
        code = await service.get_authorization_code("code123")
        assert code is not None
        assert code["client_id"] == "client123"

        # Delete authorization code
        result = await service.delete_authorization_code("code123")
        assert result is True


class TestStorageServiceNoPoolAndErrorHandling:
    """Test the "no pool" and "except Exception" defensive branches.

    Every CRUD method on StorageService follows the same shape: return a
    safe default if self.pool is unset, and return the same safe default
    (logging the error) if anything inside the `async with self.pool.acquire()`
    block raises. Covered uniformly here rather than per-method above.
    """

    @pytest.mark.asyncio
    async def test_get_client_no_pool(self):
        service = StorageService()
        service.pool = None
        assert await service.get_client("client123") is None

    @pytest.mark.asyncio
    async def test_get_client_pool_error(self):
        service = StorageService()
        service.pool = Mock()
        service.pool.acquire = Mock(side_effect=RuntimeError("db error"))
        assert await service.get_client("client123") is None

    @pytest.mark.asyncio
    async def test_store_authorization_code_no_pool(self):
        service = StorageService()
        service.pool = None
        assert await service.store_authorization_code("code123", {}) is False

    @pytest.mark.asyncio
    async def test_store_authorization_code_pool_error(self):
        service = StorageService()
        service.pool = Mock()
        service.pool.acquire = Mock(side_effect=RuntimeError("db error"))
        assert await service.store_authorization_code("code123", {}) is False

    @pytest.mark.asyncio
    async def test_get_authorization_code_no_pool(self):
        service = StorageService()
        service.pool = None
        assert await service.get_authorization_code("code123") is None

    @pytest.mark.asyncio
    async def test_get_authorization_code_pool_error(self):
        service = StorageService()
        service.pool = Mock()
        service.pool.acquire = Mock(side_effect=RuntimeError("db error"))
        assert await service.get_authorization_code("code123") is None

    @pytest.mark.asyncio
    async def test_update_authorization_code_token_no_pool(self):
        service = StorageService()
        service.pool = None
        assert await service.update_authorization_code_token("code123", {}) is False

    @pytest.mark.asyncio
    async def test_update_authorization_code_token_pool_error(self):
        service = StorageService()
        service.pool = Mock()
        service.pool.acquire = Mock(side_effect=RuntimeError("db error"))
        assert await service.update_authorization_code_token("code123", {}) is False

    @pytest.mark.asyncio
    async def test_delete_authorization_code_no_pool(self):
        service = StorageService()
        service.pool = None
        assert await service.delete_authorization_code("code123") is False

    @pytest.mark.asyncio
    async def test_delete_authorization_code_pool_error(self):
        service = StorageService()
        service.pool = Mock()
        service.pool.acquire = Mock(side_effect=RuntimeError("db error"))
        assert await service.delete_authorization_code("code123") is False

    @pytest.mark.asyncio
    async def test_store_access_token_no_pool(self):
        service = StorageService()
        service.pool = None
        assert await service.store_access_token("token123", {}) is False

    @pytest.mark.asyncio
    async def test_store_access_token_pool_error(self):
        service = StorageService()
        service.pool = Mock()
        service.pool.acquire = Mock(side_effect=RuntimeError("db error"))
        assert await service.store_access_token("token123", {}) is False

    @pytest.mark.asyncio
    async def test_get_access_token_no_pool(self):
        service = StorageService()
        service.pool = None
        assert await service.get_access_token("token123") is None

    @pytest.mark.asyncio
    async def test_get_access_token_pool_error(self):
        service = StorageService()
        service.pool = Mock()
        service.pool.acquire = Mock(side_effect=RuntimeError("db error"))
        assert await service.get_access_token("token123") is None

    @pytest.mark.asyncio
    async def test_delete_access_token_no_pool(self):
        service = StorageService()
        service.pool = None
        assert await service.delete_access_token("token123") is False

    @pytest.mark.asyncio
    async def test_delete_access_token_pool_error(self):
        service = StorageService()
        service.pool = Mock()
        service.pool.acquire = Mock(side_effect=RuntimeError("db error"))
        assert await service.delete_access_token("token123") is False

    @pytest.mark.asyncio
    async def test_store_refresh_token_no_pool(self):
        service = StorageService()
        service.pool = None
        assert await service.store_refresh_token("token123", {}) is False

    @pytest.mark.asyncio
    async def test_store_refresh_token_pool_error(self):
        service = StorageService()
        service.pool = Mock()
        service.pool.acquire = Mock(side_effect=RuntimeError("db error"))
        assert await service.store_refresh_token("token123", {}) is False

    @pytest.mark.asyncio
    async def test_get_refresh_token_no_pool(self):
        service = StorageService()
        service.pool = None
        assert await service.get_refresh_token("token123") is None

    @pytest.mark.asyncio
    async def test_get_refresh_token_pool_error(self):
        service = StorageService()
        service.pool = Mock()
        service.pool.acquire = Mock(side_effect=RuntimeError("db error"))
        assert await service.get_refresh_token("token123") is None

    @pytest.mark.asyncio
    async def test_delete_refresh_token_no_pool(self):
        service = StorageService()
        service.pool = None
        assert await service.delete_refresh_token("token123") is False

    @pytest.mark.asyncio
    async def test_delete_refresh_token_pool_error(self):
        service = StorageService()
        service.pool = Mock()
        service.pool.acquire = Mock(side_effect=RuntimeError("db error"))
        assert await service.delete_refresh_token("token123") is False

    @pytest.mark.asyncio
    async def test_register_client_no_pool(self):
        service = StorageService()
        service.pool = None
        assert await service.register_client({"redirect_uris": []}) is None

    @pytest.mark.asyncio
    async def test_register_client_pool_error(self):
        service = StorageService()
        service.pool = Mock()
        service.pool.acquire = Mock(side_effect=RuntimeError("db error"))
        assert await service.register_client({"redirect_uris": []}) is None

    @pytest.mark.asyncio
    async def test_consume_authorization_code_no_pool(self):
        service = StorageService()
        service.pool = None
        assert await service.consume_authorization_code("code123") is None

    @pytest.mark.asyncio
    async def test_consume_authorization_code_pool_error(self):
        service = StorageService()
        service.pool = Mock()
        service.pool.acquire = Mock(side_effect=RuntimeError("db error"))
        assert await service.consume_authorization_code("code123") is None


class _ContextManagerMock:
    def __init__(self, return_value):
        self.return_value = return_value

    async def __aenter__(self):
        return self.return_value

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        return None


class TestStorageTimezoneAndDSN:
    """Regression tests for timezone handling and DSN construction (#22)."""

    @staticmethod
    def _service_with_pool():
        service = StorageService()
        mock_conn = AsyncMock()
        mock_pool = AsyncMock()
        mock_pool.acquire = lambda: _ContextManagerMock(mock_conn)
        service.pool = mock_pool
        return service, mock_conn

    @pytest.mark.asyncio
    async def test_store_authorization_code_stores_utc_aware_datetime(self):
        """expires_at must be stored as a tz-aware UTC datetime, not naive local time."""
        service, mock_conn = self._service_with_pool()
        expires_at = time.time() + 600

        code_data = {
            "client_id": "client123",
            "redirect_uri": "http://localhost:3000/callback",
            "scope": "read",
            "code_challenge": "challenge123",
            "code_challenge_method": "S256",
            "expires_at": expires_at,
            "state": "state_123",
        }

        assert await service.store_authorization_code("code123", code_data) is True

        args = mock_conn.execute.call_args[0]
        stored = args[
            7
        ]  # (sql, code, client_id, redirect_uri, scope, challenge, method, expires_at, state)
        assert isinstance(stored, datetime)
        assert stored.tzinfo is not None
        assert stored.utcoffset() == timedelta(0)
        assert stored.timestamp() == pytest.approx(expires_at)

    @pytest.mark.asyncio
    async def test_store_access_token_stores_utc_aware_datetime(self):
        """Access token expires_at must be tz-aware UTC."""
        service, mock_conn = self._service_with_pool()
        expires_at = time.time() + 3600

        assert (
            await service.store_access_token(
                "token123", {"client_id": "c1", "expires_at": expires_at}
            )
            is True
        )

        args = mock_conn.execute.call_args[0]
        stored = args[4]  # (sql, token, client_id, scope, expires_at)
        assert isinstance(stored, datetime)
        assert stored.tzinfo is not None
        assert stored.utcoffset() == timedelta(0)
        assert stored.timestamp() == pytest.approx(expires_at)

    @pytest.mark.asyncio
    async def test_store_refresh_token_stores_utc_aware_datetime(self):
        """Refresh token expires_at must be tz-aware UTC."""
        service, mock_conn = self._service_with_pool()
        expires_at = time.time() + 7200

        assert (
            await service.store_refresh_token(
                "token123",
                {"client_id": "c1", "access_token": "a1", "expires_at": expires_at},
            )
            is True
        )

        args = mock_conn.execute.call_args[0]
        stored = args[5]  # (sql, token, client_id, access_token, scope, expires_at)
        assert isinstance(stored, datetime)
        assert stored.tzinfo is not None
        assert stored.utcoffset() == timedelta(0)
        assert stored.timestamp() == pytest.approx(expires_at)

    @pytest.mark.asyncio
    async def test_connect_passes_params_as_kwargs_not_dsn(self):
        """Passwords with URL-special characters must be passed as separate parameters."""
        service = StorageService(
            host="db.example.com",
            port=5433,
            database="legifrance",
            username="app",
            password="EXAMPLE_p@ss:w/rd?#1",  # notsecret
        )
        mock_pool = AsyncMock()

        with patch(
            "legifrance_mcp.src.storage.storage_service.asyncpg.create_pool",
            new=AsyncMock(return_value=mock_pool),
        ) as mock_create:
            with patch.object(service, "_create_table", new_callable=AsyncMock):
                with patch.object(service, "purge_expired", new_callable=AsyncMock):
                    await service.connect()

        mock_create.assert_called_once()
        _, kwargs = mock_create.call_args
        assert mock_create.call_args[0] == ()  # no positional DSN string
        assert kwargs["host"] == "db.example.com"
        assert kwargs["port"] == 5433
        assert kwargs["user"] == "app"
        assert kwargs["password"] == "EXAMPLE_p@ss:w/rd?#1"  # notsecret
        assert kwargs["database"] == "legifrance"
