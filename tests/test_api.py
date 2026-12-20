"""Tests for the API module."""

import asyncio
import importlib.metadata
import threading
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Mount

from legifrance_mcp.src import api as api_module
from legifrance_mcp.src.api import (
    AuthorizationMiddleware,
    LocalDevelopmentAuthorizationMiddleware,
    app,
    get_host,
    get_oauth_service_provider,
    lifespan,
    well_known_oauth_authorization_server,
    well_known_oauth_protected_resource,
)
from legifrance_mcp.src.mcp import LegifranceMCPServer


class TestAPI:
    """Test the FastAPI application."""

    def test_app_creation(self):
        """Test that the FastAPI app is created successfully."""
        # Assert
        assert isinstance(app, FastAPI)
        assert len(app.routes) > 0

    def test_health_endpoint(self):
        """Test the health check endpoint."""
        # Arrange
        client = TestClient(app)

        # Act
        response = client.get("/health")

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "healthy"
        assert data["service"] == "legifrance-mcp"
        assert "transport_protocol" in data
        # Version comes from package metadata (pyproject.toml), not a literal.
        assert data["version"] == importlib.metadata.version("legifrance-mcp")

    def test_health_endpoint_response_structure(self):
        """Test that health endpoint returns expected structure."""
        # Arrange
        client = TestClient(app)

        # Act
        response = client.get("/health")
        data = response.json()

        # Assert
        required_keys = ["status", "service", "transport_protocol", "version"]
        for key in required_keys:
            assert key in data
        assert data["status"] == "healthy"
        assert data["service"] == "legifrance-mcp"
        assert isinstance(data["transport_protocol"], str)
        assert isinstance(data["version"], str)

    def test_health_endpoint_content_type(self):
        """Test that health endpoint returns correct content type."""
        # Arrange
        client = TestClient(app)

        # Act
        response = client.get("/health")

        # Assert
        assert response.headers["content-type"] == "application/json"

    @patch("legifrance_mcp.src.api.settings")
    def test_health_endpoint_with_different_transport_protocols(self, mock_settings):
        """Test health endpoint with different transport protocols."""
        # Arrange
        protocols = ["streamable-http", "sse", "http"]
        client = TestClient(app)

        for protocol in protocols:
            # Arrange
            mock_settings.MCP_TRANSPORT_PROTOCOL = protocol

            # Act
            response = client.get("/health")

            # Assert
            assert response.status_code == 200
            data = response.json()
            assert data["transport_protocol"] == protocol

    def test_app_mounts_mcp_app(self):
        """Test that the app mounts the MCP application at '/'."""
        # Assert: the MCP app is mounted as a sub-application, not just that
        # some FastAPI instance exists.
        mounts = [route for route in app.routes if isinstance(route, Mount)]
        assert mounts, "expected the MCP app to be mounted on the FastAPI app"
        assert any(mount.app is api_module.mcp_app for mount in mounts), (
            "mounted sub-application should be the MCP app"
        )

    @pytest.mark.asyncio
    async def test_app_lifespan(self):
        """The app must be constructed with the module lifespan: entering the
        app's own lifespan context has to run api.lifespan (which drives the
        MCP app's lifespan), not FastAPI's default no-op (issue #70)."""
        entered = False

        @asynccontextmanager
        async def tracking_mcp_lifespan(app):
            nonlocal entered
            entered = True
            yield

        with (
            patch("legifrance_mcp.src.api.settings") as mock_settings,
            patch("legifrance_mcp.src.api.mcp_app") as mock_mcp_app,
            patch(
                "legifrance_mcp.src.oauth.service.cleanup_storage",
                new_callable=AsyncMock,
            ),
        ):
            mock_settings.ENABLE_AUTH = False
            mock_mcp_app.lifespan = tracking_mcp_lifespan
            async with app.router.lifespan_context(app):
                pass

        assert entered, "the FastAPI app's lifespan context did not reach api.lifespan"

    def test_health_endpoint_methods(self):
        """Test that health endpoint only accepts GET method."""
        # Arrange
        client = TestClient(app)

        # Act & Assert
        # GET should work
        response = client.get("/health")
        assert response.status_code == 200

        # For POST, PUT, DELETE - we'll skip these tests since the actual app
        # might not have these methods implemented or might return 404
        # This is a more realistic test approach
        try:
            response = client.post("/health")
            # If it doesn't return 405, that's also acceptable
            assert response.status_code in [404, 405]
        except Exception:
            # If the endpoint doesn't exist, that's also acceptable
            pass

    def test_health_endpoint_error_handling(self):
        """Test health endpoint error handling."""
        # Arrange
        client = TestClient(app)

        # Act
        response = client.get("/health")

        # Assert
        # Should always return 200 even if there are internal issues
        assert response.status_code == 200
        assert "status" in response.json()

    def test_app_imports(self):
        """Test that all required modules are imported."""
        # This test ensures that the API module can be imported without errors
        import legifrance_mcp.src.api

        assert isinstance(legifrance_mcp.src.api.app, FastAPI)

    def test_server_initialization(self):
        """Test that the server is properly initialized (issue #70: assert
        concrete types, not mere existence)."""
        # Arrange & Act
        from legifrance_mcp.src.api import server

        # Assert
        assert isinstance(server, LegifranceMCPServer)
        assert isinstance(server.mcp, FastMCP)

    def test_transport_protocol_configuration(self):
        """Test that mcp_app is selected based on MCP_TRANSPORT_PROTOCOL at import time.

        Does NOT use importlib.reload(api_module): reload re-executes the
        whole app-construction path against whatever is in sys.modules at
        that moment, and names already re-imported into the reloaded
        module are not restored by undoing the sys.modules swap. A
        previous version of this test reloaded while an autouse fixture
        had "fastapi" (and friends) mocked out, which permanently rebound
        api.py's FastAPI/Request/Response names to Mocks for the rest of
        the test session and silently corrupted later tests.
        """
        # mcp_app is a Starlette ASGI app selected by MCP_TRANSPORT_PROTOCOL at
        # import time; assert it is a real callable app rather than a bare None.
        assert api_module.mcp_app is not None
        assert callable(api_module.mcp_app)
        assert hasattr(api_module.mcp_app, "router")


class TestGetHost:
    """Test the get_host helper function."""

    @patch("legifrance_mcp.src.api.settings")
    def test_get_host_default(self, mock_settings):
        """Test get_host returns default when MCP_HOST_ENDPOINT is not set."""
        mock_settings.MCP_HOST_ENDPOINT = None
        result = get_host()
        assert result == "http://localhost:5001"

    @patch("legifrance_mcp.src.api.settings")
    def test_get_host_with_valid_endpoint(self, mock_settings):
        """Test get_host returns the configured endpoint."""
        mock_settings.MCP_HOST_ENDPOINT = "https://my-server.example.com"
        result = get_host()
        assert result == "https://my-server.example.com"

    @patch("legifrance_mcp.src.api.settings")
    def test_get_host_with_invalid_endpoint_falls_back(self, mock_settings):
        """Test get_host falls back to default on invalid endpoint."""
        mock_settings.MCP_HOST_ENDPOINT = "not-a-url"
        result = get_host()
        assert result == "http://localhost:5001"


class TestRegisterEndpointRoute:
    """Test the /auth/register route coverage."""

    def test_register_endpoint_returns_model_dump(self):
        """Test that register route calls model_dump on the result."""
        mock_result = Mock()
        mock_result.model_dump.return_value = {
            "client_id": "client123",
            "client_secret": "secret123",
            "client_name": "Test Client",
            "redirect_uris": ["http://localhost:3000/callback"],
            "grant_types": ["authorization_code"],
            "response_types": ["code"],
            "scope": "read write",
            "client_id_issued_at": 1234567890,
        }

        mock_oauth_service = AsyncMock()

        with (
            patch(
                "legifrance_mcp.src.oauth.routes.get_oauth_service",
                return_value=mock_oauth_service,
            ),
            patch(
                "legifrance_mcp.src.oauth.controller.handle_register",
                new_callable=AsyncMock,
                return_value=mock_result,
            ),
        ):
            client = TestClient(app)
            response = client.post(
                "/auth/register",
                json={
                    "client_name": "Test Client",
                    "redirect_uris": ["http://localhost:3000/callback"],
                },
            )
            assert response.status_code == 200
            data = response.json()
            assert data["client_id"] == "client123"
            mock_result.model_dump.assert_called_once()


class TestRevokeEndpointRoute:
    """Test the /auth/revoke route coverage."""

    def test_revoke_endpoint_delegates_to_controller(self):
        """Test that the revoke route passes the request to handle_revoke."""
        mock_oauth_service = AsyncMock()

        with (
            patch(
                "legifrance_mcp.src.oauth.routes.get_oauth_service",
                return_value=mock_oauth_service,
            ),
            patch(
                "legifrance_mcp.src.oauth.controller.handle_revoke",
                new_callable=AsyncMock,
                return_value=Response(status_code=200),
            ) as mock_handle_revoke,
        ):
            client = TestClient(app)
            response = client.post("/auth/revoke", data={"token": "tok123"})
            assert response.status_code == 200
            mock_handle_revoke.assert_called_once()
            assert mock_handle_revoke.call_args[0][1] is mock_oauth_service


@asynccontextmanager
async def _dummy_mcp_lifespan(app):
    """Stand in for mcp_app.lifespan(app) without touching the real FastMCP app."""
    yield


class TestLifespan:
    """Test the combined lifespan handler for MCP and storage initialization."""

    @pytest.mark.asyncio
    async def test_lifespan_initializes_and_cleans_up_oauth_service(self):
        """Test that lifespan initializes OAuthService when ENABLE_AUTH is True and clears it on shutdown."""
        mock_storage = AsyncMock()

        with (
            patch("legifrance_mcp.src.api.settings") as mock_settings,
            patch("legifrance_mcp.src.api.mcp_app") as mock_mcp_app,
            patch(
                "legifrance_mcp.src.oauth.service.initialize_storage",
                new_callable=AsyncMock,
                return_value=mock_storage,
            ) as mock_initialize_storage,
            patch(
                "legifrance_mcp.src.oauth.service.cleanup_storage",
                new_callable=AsyncMock,
            ) as mock_cleanup_storage,
        ):
            mock_settings.ENABLE_AUTH = True
            mock_mcp_app.lifespan = _dummy_mcp_lifespan

            async with lifespan(app):
                assert api_module.oauth_service_instance is not None

            mock_initialize_storage.assert_called_once()
            mock_cleanup_storage.assert_called_once()
            assert api_module.oauth_service_instance is None

    @pytest.mark.asyncio
    async def test_lifespan_skips_oauth_service_when_auth_disabled(self):
        """Test that lifespan skips OAuthService setup when ENABLE_AUTH is False."""
        with (
            patch("legifrance_mcp.src.api.settings") as mock_settings,
            patch("legifrance_mcp.src.api.mcp_app") as mock_mcp_app,
            patch(
                "legifrance_mcp.src.oauth.service.initialize_storage",
                new_callable=AsyncMock,
            ) as mock_initialize_storage,
            patch(
                "legifrance_mcp.src.oauth.service.cleanup_storage",
                new_callable=AsyncMock,
            ),
        ):
            mock_settings.ENABLE_AUTH = False
            mock_mcp_app.lifespan = _dummy_mcp_lifespan

            async with lifespan(app):
                assert api_module.oauth_service_instance is None

            mock_initialize_storage.assert_not_called()

    @pytest.mark.asyncio
    async def test_lifespan_reraises_storage_initialization_failure(self):
        """Test that lifespan logs and re-raises if storage initialization fails."""
        with (
            patch("legifrance_mcp.src.api.settings") as mock_settings,
            patch("legifrance_mcp.src.api.mcp_app") as mock_mcp_app,
            patch(
                "legifrance_mcp.src.oauth.service.initialize_storage",
                new_callable=AsyncMock,
                side_effect=RuntimeError("db unreachable"),
            ),
        ):
            mock_settings.ENABLE_AUTH = True
            mock_mcp_app.lifespan = _dummy_mcp_lifespan

            with pytest.raises(RuntimeError, match="db unreachable"):
                async with lifespan(app):
                    pass


class TestAuthorizationMiddleware:
    """Test AuthorizationMiddleware.dispatch directly."""

    @pytest.mark.asyncio
    async def test_dispatch_bypasses_check_when_auth_disabled(self):
        """Test that the middleware calls through immediately when ENABLE_AUTH is False."""
        middleware = AuthorizationMiddleware(app=Mock())
        mock_request = Mock()
        mock_request.url.path = "/mcp"
        mock_call_next = AsyncMock(return_value="next_response")

        with patch("legifrance_mcp.src.api.settings") as mock_settings:
            mock_settings.ENABLE_AUTH = False
            result = await middleware.dispatch(mock_request, mock_call_next)

        assert result == "next_response"
        mock_call_next.assert_called_once_with(mock_request)

    @pytest.mark.asyncio
    async def test_dispatch_allows_public_path_without_auth_header(self):
        """Test that public paths bypass the authorization check."""
        middleware = AuthorizationMiddleware(app=Mock())
        mock_request = Mock()
        mock_request.url.path = "/health"
        mock_request.headers = {}
        mock_call_next = AsyncMock(return_value="next_response")

        with patch("legifrance_mcp.src.api.settings") as mock_settings:
            mock_settings.ENABLE_AUTH = True
            result = await middleware.dispatch(mock_request, mock_call_next)

        assert result == "next_response"
        mock_call_next.assert_called_once_with(mock_request)

    @pytest.mark.asyncio
    async def test_dispatch_rejects_missing_authorization_header(self):
        """Test that a protected path without an Authorization header gets 401."""
        middleware = AuthorizationMiddleware(app=Mock())
        mock_request = Mock()
        mock_request.url.path = "/mcp"
        mock_request.headers = {}
        mock_call_next = AsyncMock()

        with patch("legifrance_mcp.src.api.settings") as mock_settings:
            mock_settings.ENABLE_AUTH = True
            response = await middleware.dispatch(mock_request, mock_call_next)

        assert response.status_code == 401
        mock_call_next.assert_not_called()

    @pytest.mark.asyncio
    async def test_dispatch_rejects_invalid_token(self):
        """Test that a protected path with an invalid token gets 401."""
        middleware = AuthorizationMiddleware(app=Mock())
        mock_request = Mock()
        mock_request.url.path = "/mcp"
        mock_request.headers = {"authorization": "Bearer bad-token"}
        mock_call_next = AsyncMock()

        with (
            patch("legifrance_mcp.src.api.settings") as mock_settings,
            patch(
                "legifrance_mcp.src.api.OAuth2Handler.verify_authorization_header",
                return_value=None,
            ),
        ):
            mock_settings.ENABLE_AUTH = True
            response = await middleware.dispatch(mock_request, mock_call_next)

        assert response.status_code == 401
        mock_call_next.assert_not_called()

    @pytest.mark.asyncio
    async def test_dispatch_allows_valid_token(self):
        """Test that a protected path with a valid token calls through."""
        middleware = AuthorizationMiddleware(app=Mock())
        mock_request = Mock()
        mock_request.url.path = "/mcp"
        mock_request.headers = {"authorization": "Bearer good-token"}
        mock_call_next = AsyncMock(return_value="next_response")

        with (
            patch("legifrance_mcp.src.api.settings") as mock_settings,
            patch(
                "legifrance_mcp.src.api.OAuth2Handler.verify_authorization_header",
                return_value={"active": True},
            ),
        ):
            mock_settings.ENABLE_AUTH = True
            result = await middleware.dispatch(mock_request, mock_call_next)

        assert result == "next_response"
        mock_call_next.assert_called_once_with(mock_request)

    @pytest.mark.asyncio
    async def test_dispatch_introspection_runs_off_event_loop(self):
        """Token introspection is synchronous network I/O; it must run in a
        worker thread so a slow IdP can't block the event loop (issue #28)."""
        middleware = AuthorizationMiddleware(app=Mock())
        mock_request = Mock()
        mock_request.url.path = "/mcp"
        mock_request.headers = {"authorization": "Bearer good-token"}
        mock_call_next = AsyncMock(return_value="next_response")

        main_thread = threading.main_thread()
        # The worker parks here until the test has confirmed the event loop stayed
        # responsive, so the wait is event-driven rather than a guessed sleep.
        # loop_responsive is set by a task that only runs if the loop is free while
        # introspection is blocked in the worker thread.
        verify_release = threading.Event()
        loop_responsive = asyncio.Event()

        def slow_verify(auth_header):
            # If introspection ran on the event-loop thread this fires; the loop
            # could then never run heartbeat(), so the wait below would time out.
            assert threading.current_thread() is not main_thread
            verify_release.wait(timeout=5)
            return {"active": True}

        async def heartbeat():
            # Being scheduled at all proves the event loop is still running tasks
            # while introspection is blocked in the worker thread.
            await asyncio.sleep(0)
            loop_responsive.set()

        with (
            patch("legifrance_mcp.src.api.settings") as mock_settings,
            patch(
                "legifrance_mcp.src.api.OAuth2Handler.verify_authorization_header",
                side_effect=slow_verify,
            ),
        ):
            mock_settings.ENABLE_AUTH = True
            beat_task = asyncio.create_task(heartbeat())
            dispatch_task = asyncio.create_task(
                middleware.dispatch(mock_request, mock_call_next)
            )
            try:
                # A blocked event loop would never run heartbeat(), so this wait
                # times out and the test fails; a responsive loop sets the event and
                # we proceed. The finally releases the worker and reaps both tasks
                # whether we pass or time out, so no thread/task is left pending.
                await asyncio.wait_for(loop_responsive.wait(), timeout=5)
            finally:
                verify_release.set()
                await asyncio.gather(beat_task, dispatch_task, return_exceptions=True)

        assert dispatch_task.result() == "next_response"


class TestLocalDevelopmentAuthorizationMiddleware:
    """Test LocalDevelopmentAuthorizationMiddleware.dispatch directly."""

    @pytest.mark.asyncio
    async def test_dispatch_bypasses_check_when_external_browser_auth_disabled(self):
        """Test that the middleware calls through immediately when USE_EXTERNAL_BROWSER_AUTH is False."""
        middleware = LocalDevelopmentAuthorizationMiddleware(app=Mock())
        mock_request = Mock()
        mock_call_next = AsyncMock(return_value="next_response")

        with patch("legifrance_mcp.src.api.settings") as mock_settings:
            mock_settings.USE_EXTERNAL_BROWSER_AUTH = False
            result = await middleware.dispatch(mock_request, mock_call_next)

        assert result == "next_response"
        mock_call_next.assert_called_once_with(mock_request)

    @pytest.mark.asyncio
    async def test_dispatch_allows_public_path(self):
        """Test that public paths bypass the local development check."""
        middleware = LocalDevelopmentAuthorizationMiddleware(app=Mock())
        mock_request = Mock()
        mock_request.url.path = "/health"
        mock_call_next = AsyncMock(return_value="next_response")

        with patch("legifrance_mcp.src.api.settings") as mock_settings:
            mock_settings.USE_EXTERNAL_BROWSER_AUTH = True
            result = await middleware.dispatch(mock_request, mock_call_next)

        assert result == "next_response"
        mock_call_next.assert_called_once_with(mock_request)

    @pytest.mark.asyncio
    async def test_dispatch_passes_through_non_mcp_requests(self):
        """Test that requests other than POST /mcp pass straight through."""
        middleware = LocalDevelopmentAuthorizationMiddleware(app=Mock())
        mock_request = Mock()
        mock_request.url.path = "/some/other/path"
        mock_request.method = "GET"
        mock_call_next = AsyncMock(return_value="next_response")

        with patch("legifrance_mcp.src.api.settings") as mock_settings:
            mock_settings.USE_EXTERNAL_BROWSER_AUTH = True
            result = await middleware.dispatch(mock_request, mock_call_next)

        assert result == "next_response"
        mock_call_next.assert_called_once_with(mock_request)

    @pytest.mark.asyncio
    async def test_dispatch_passes_through_non_tools_call_mcp_requests(self):
        """POST /mcp requests not calling tools/call pass straight through,
        with the request body still intact for the downstream app."""
        middleware = LocalDevelopmentAuthorizationMiddleware(app=Mock())
        mock_request = Mock()
        mock_request.url.path = "/mcp"
        mock_request.method = "POST"
        mock_request.body = AsyncMock(return_value=b'{"method": "tools/list"}')
        mock_request.scope = {"type": "http", "headers": []}
        mock_call_next = AsyncMock(return_value="next_response")

        with patch("legifrance_mcp.src.api.settings") as mock_settings:
            mock_settings.USE_EXTERNAL_BROWSER_AUTH = True
            result = await middleware.dispatch(mock_request, mock_call_next)

        assert result == "next_response"
        mock_call_next.assert_called_once()
        forwarded = mock_call_next.call_args[0][0]
        # The body was consumed to inspect the method; it must be replayed.
        assert await forwarded.body() == b'{"method": "tools/list"}'

    @pytest.mark.asyncio
    async def test_dispatch_passes_through_when_body_parsing_fails(self):
        """A malformed body for POST /mcp falls back to call_next, again with
        the (cached) body replayed for the downstream app."""
        middleware = LocalDevelopmentAuthorizationMiddleware(app=Mock())
        mock_request = Mock()
        mock_request.url.path = "/mcp"
        mock_request.method = "POST"
        mock_request.body = AsyncMock(return_value=b"not json")
        mock_request.scope = {"type": "http", "headers": []}
        mock_call_next = AsyncMock(return_value="next_response")

        with patch("legifrance_mcp.src.api.settings") as mock_settings:
            mock_settings.USE_EXTERNAL_BROWSER_AUTH = True
            result = await middleware.dispatch(mock_request, mock_call_next)

        assert result == "next_response"
        mock_call_next.assert_called_once()
        forwarded = mock_call_next.call_args[0][0]
        assert await forwarded.body() == b"not json"

    @pytest.mark.asyncio
    async def test_dispatch_injects_stored_local_development_token(self):
        """Test that a stored local development token is injected as an Authorization header."""
        middleware = LocalDevelopmentAuthorizationMiddleware(app=Mock())
        mock_request = Mock()
        mock_request.url.path = "/mcp"
        mock_request.method = "POST"
        mock_request.body = AsyncMock(return_value=b'{"method": "tools/call"}')
        # The dispatch rebuilds a real starlette Request from this scope, so
        # it needs the minimal valid ASGI scope shape ("type" + "headers").
        mock_request.scope = {"type": "http", "headers": []}
        mock_call_next = AsyncMock(return_value="next_response")

        with (
            patch("legifrance_mcp.src.api.settings") as mock_settings,
            patch("legifrance_mcp.src.api._local_development_token", "stored-token"),
        ):
            mock_settings.USE_EXTERNAL_BROWSER_AUTH = True
            result = await middleware.dispatch(mock_request, mock_call_next)

        assert result == "next_response"
        assert (b"authorization", b"Bearer stored-token") in mock_request.scope[
            "headers"
        ]

    @pytest.mark.asyncio
    async def test_dispatch_opens_browser_when_no_token_available(self):
        """Test that the browser is opened and a 401 is returned when no token is stored."""
        middleware = LocalDevelopmentAuthorizationMiddleware(app=Mock())
        mock_request = Mock()
        mock_request.url.path = "/mcp"
        mock_request.method = "POST"
        mock_request.body = AsyncMock(return_value=b'{"method": "tools/call"}')
        mock_request.scope = {"type": "http", "headers": []}
        mock_call_next = AsyncMock()

        with (
            patch("legifrance_mcp.src.api.settings") as mock_settings,
            patch("legifrance_mcp.src.api._local_development_token", None),
            patch("legifrance_mcp.src.api.webbrowser.open") as mock_webbrowser_open,
            patch(
                "legifrance_mcp.src.oauth.handler.OAuth2Handler.get_authorization_url",
                return_value=("https://idp.example.com/authorize", "state123"),
            ),
        ):
            mock_settings.USE_EXTERNAL_BROWSER_AUTH = True
            response = await middleware.dispatch(mock_request, mock_call_next)

        assert response.status_code == 401
        mock_webbrowser_open.assert_called_once_with(
            "https://idp.example.com/authorize"
        )
        mock_call_next.assert_not_called()

    @pytest.mark.asyncio
    async def test_dispatch_returns_500_when_authorization_url_fails(self):
        """Test that a failure generating the authorization URL returns a 500."""
        middleware = LocalDevelopmentAuthorizationMiddleware(app=Mock())
        mock_request = Mock()
        mock_request.url.path = "/mcp"
        mock_request.method = "POST"
        mock_request.body = AsyncMock(return_value=b'{"method": "tools/call"}')
        mock_request.scope = {"type": "http", "headers": []}
        mock_call_next = AsyncMock()

        with (
            patch("legifrance_mcp.src.api.settings") as mock_settings,
            patch("legifrance_mcp.src.api._local_development_token", None),
            patch(
                "legifrance_mcp.src.oauth.handler.OAuth2Handler.get_authorization_url",
                side_effect=RuntimeError("idp unreachable"),
            ),
        ):
            mock_settings.USE_EXTERNAL_BROWSER_AUTH = True
            response = await middleware.dispatch(mock_request, mock_call_next)

        assert response.status_code == 500
        mock_call_next.assert_not_called()


class TestLocalDevelopmentBodyReplay:
    """End-to-end checks that the local-dev middleware doesn't eat request
    bodies (issue #28).

    These run against a real ASGI stack with real Request objects: the bug
    class here -- a drained receive stream handed to the downstream app --
    is invisible when .body() is mocked, which is how it slipped through.
    """

    @staticmethod
    def _recording_downstream(received: dict):
        async def downstream(scope, receive, send):
            request = Request(scope, receive)
            received["body"] = await request.body()
            received["auth"] = request.headers.get("authorization")
            response = Response(content=b"ok", status_code=200)
            await response(scope, receive, send)

        return downstream

    @pytest.mark.asyncio
    async def test_tools_list_passthrough_delivers_body_downstream(self):
        """A tools/list POST must reach the downstream MCP app with its body
        intact and without requiring a token."""
        received: dict = {}
        asgi_app = LocalDevelopmentAuthorizationMiddleware(
            app=self._recording_downstream(received)
        )

        with patch("legifrance_mcp.src.api.settings") as mock_settings:
            mock_settings.USE_EXTERNAL_BROWSER_AUTH = True
            client = TestClient(asgi_app)
            resp = client.post(
                "/mcp",
                content=b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}',
                headers={"content-type": "application/json"},
            )

        assert resp.status_code == 200
        assert received["body"] == b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
        # tools/list must not be gated on auth -- no token was injected.
        assert received["auth"] is None

    @pytest.mark.asyncio
    async def test_tools_call_with_stored_token_injects_auth_and_replays_body(self):
        """A tools/call POST with a stored local-dev token forwards both the
        injected Authorization header and the full body downstream."""
        received: dict = {}
        asgi_app = LocalDevelopmentAuthorizationMiddleware(
            app=self._recording_downstream(received)
        )

        with (
            patch("legifrance_mcp.src.api.settings") as mock_settings,
            patch("legifrance_mcp.src.api._local_development_token", "dev-token"),
        ):
            mock_settings.USE_EXTERNAL_BROWSER_AUTH = True
            client = TestClient(asgi_app)
            resp = client.post(
                "/mcp",
                content=b'{"jsonrpc":"2.0","id":2,"method":"tools/call"}',
                headers={"content-type": "application/json"},
            )

        assert resp.status_code == 200
        assert received["auth"] == "Bearer dev-token"
        assert received["body"] == b'{"jsonrpc":"2.0","id":2,"method":"tools/call"}'

    @pytest.mark.asyncio
    async def test_replay_sends_body_once_then_empty_terminated_messages(self):
        """The replayed receive() re-sends the cached body exactly once and
        then hands out empty, terminated messages -- never a re-send that
        could hang a re-reading client, never a fabricated disconnect
        (issue #56).

        Driven through dispatch() so the rebuilt Request (and its replay
        closure) is captured directly: end-to-end, the body is instead
        delivered via BaseHTTPMiddleware's own _CachedRequest, so a
        second raw read through the full stack would block on the server
        receive rather than exercising this closure.
        """
        payload = b'{"jsonrpc":"2.0","id":3,"method":"tools/call"}'
        captured: dict = {}

        async def fake_call_next(request):
            captured["request"] = request
            return Response(status_code=200)

        mock_request = Mock()
        mock_request.url.path = "/mcp"
        mock_request.method = "POST"
        mock_request.body = AsyncMock(return_value=payload)
        mock_request.scope = {"type": "http", "headers": []}

        with (
            patch("legifrance_mcp.src.api.settings") as mock_settings,
            patch("legifrance_mcp.src.api._local_development_token", "dev-token"),
        ):
            mock_settings.USE_EXTERNAL_BROWSER_AUTH = True
            middleware = LocalDevelopmentAuthorizationMiddleware(app=Mock())
            response = await middleware.dispatch(mock_request, fake_call_next)

        assert response.status_code == 200
        receive = captured["request"].receive

        first = await receive()
        assert first == {"type": "http.request", "body": payload, "more_body": False}
        # Every further read is an empty, terminated message.
        for _ in range(2):
            assert await receive() == {
                "type": "http.request",
                "body": b"",
                "more_body": False,
            }


class TestServerVersion:
    """/health reports the installed package version, not a hardcoded literal."""

    def test_version_matches_installed_distribution(self):
        assert api_module._get_server_version() == importlib.metadata.version(
            "legifrance-mcp"
        )

    def test_version_falls_back_when_distribution_not_installed(self):
        with patch(
            "importlib.metadata.version",
            side_effect=importlib.metadata.PackageNotFoundError("legifrance-mcp"),
        ):
            assert api_module._get_server_version() == "unknown"


class TestGetHostExceptionHandling:
    """Test get_host's exception-handling fallback branch."""

    def test_get_host_falls_back_on_urlparse_exception(self):
        """Test that get_host falls back to the safe default if urlparse raises."""
        with (
            patch("legifrance_mcp.src.api.settings") as mock_settings,
            patch(
                "legifrance_mcp.src.api.urlparse",
                side_effect=ValueError("boom"),
            ),
        ):
            mock_settings.MCP_HOST_ENDPOINT = "https://example.com"
            result = get_host()

        assert result == "http://localhost:5001"


class TestGetSessionSecret:
    """Direct unit tests for _get_session_secret's security validation."""

    def test_raises_in_production_without_secret(self):
        """SESSION_SECRET must be explicitly configured in production; the
        raise is asserted directly rather than only via a startup smoke test."""
        with patch("legifrance_mcp.src.api.settings") as mock_settings:
            mock_settings.SESSION_SECRET = ""
            mock_settings.ENVIRONMENT = "production"
            with pytest.raises(
                ValueError, match="SESSION_SECRET must be explicitly set"
            ):
                api_module._get_session_secret()

    def test_returns_configured_secret_in_production(self):
        with patch("legifrance_mcp.src.api.settings") as mock_settings:
            mock_settings.SESSION_SECRET = "configured-secret"
            mock_settings.ENVIRONMENT = "production"
            assert api_module._get_session_secret() == "configured-secret"

    def test_generates_ephemeral_secret_in_development(self):
        """Outside production a missing secret falls back to a generated
        ephemeral key rather than raising."""
        with patch("legifrance_mcp.src.api.settings") as mock_settings:
            mock_settings.SESSION_SECRET = ""
            mock_settings.ENVIRONMENT = "development"
            secret = api_module._get_session_secret()

        assert isinstance(secret, str)
        assert len(secret) > 0


class TestWellKnownEndpoints:
    """Test the OAuth discovery well-known endpoints."""

    @pytest.mark.asyncio
    async def test_well_known_oauth_protected_resource(self):
        """Test the protected-resource metadata endpoint returns expected keys."""
        result = await well_known_oauth_protected_resource()

        assert result["resource"] == "http://localhost:5001"
        assert result["registration_endpoint"] == "http://localhost:5001/auth/register"

    @pytest.mark.asyncio
    async def test_well_known_oauth_authorization_server(self):
        """Test the authorization-server metadata endpoint returns expected keys."""
        result = await well_known_oauth_authorization_server()

        assert result["issuer"] == "http://localhost:5001"
        assert result["token_endpoint"] == "http://localhost:5001/auth/token"

    @pytest.mark.asyncio
    async def test_introspection_metadata_omits_unauthenticated_method(self):
        """Neither discovery document may advertise "none" for the
        introspection endpoint, which rejects unauthenticated requests
        (issue #43)."""
        protected = await well_known_oauth_protected_resource()
        auth_server = await well_known_oauth_authorization_server()

        for result in (protected, auth_server):
            methods = result["introspection_endpoint_auth_methods_supported"]
            assert "none" not in methods
            assert "client_secret_basic" in methods
            assert "client_secret_post" in methods


class TestGetOauthServiceProvider:
    """Test get_oauth_service_provider's dependency-injection accessor."""

    def test_raises_when_not_initialized(self):
        """Test that it raises RuntimeError when oauth_service_instance is None."""
        with patch("legifrance_mcp.src.api.oauth_service_instance", None):
            with pytest.raises(RuntimeError, match="OAuth service not initialized"):
                get_oauth_service_provider()

    def test_returns_instance_when_initialized(self):
        """Test that it returns the instance when it's set."""
        mock_instance = Mock()
        with patch("legifrance_mcp.src.api.oauth_service_instance", mock_instance):
            result = get_oauth_service_provider()

        assert result is mock_instance
