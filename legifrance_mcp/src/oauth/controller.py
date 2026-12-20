"""OAuth controller module containing FastAPI route handlers.

This module provides HTTP endpoints for OAuth 2.0 operations including:
- Authorization endpoint
- Token endpoint
- Client registration
- Token introspection
"""

import base64
import hmac
from typing import Any, Dict
from urllib.parse import urlencode, urlparse

from fastapi import HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import ValidationError

from legifrance_mcp.src.settings import settings
from legifrance_mcp.utils.pylogger import get_python_logger

from .handler import OAuth2Handler
from .models import (
    AuthorizationCodeTokenRequest,
    ClientCredentialsTokenRequest,
    ClientRegistrationRequest,
    ClientRegistrationResponse,
    RefreshTokenRequest,
)
from .service import OAuthService, verify_code_challenge

logger = get_python_logger(settings.PYTHON_LOG_LEVEL)

# Imported lazily and conditionally to avoid a circular import
# (api.py -> oauth/routes.py -> this module); guaranteed consistent with
# the runtime check below since USE_EXTERNAL_BROWSER_AUTH is read once at
# process startup. Declared here so it's never "possibly unbound".
api_module: Any = None
if settings.USE_EXTERNAL_BROWSER_AUTH:  # pragma: no cover
    # Only reachable by importing this module with USE_EXTERNAL_BROWSER_AUTH
    # already set; see api.py's MCP_TRANSPORT_PROTOCOL pragma for why a safe
    # reimport-based test is disproportionate here.
    import legifrance_mcp.src.api as api_module


async def handle_callback(request: Request, oauth_service: OAuthService) -> Response:
    """Handle OAuth callback endpoint."""
    code = request.query_params.get("code")
    state = request.query_params.get("state")

    if not code or not state:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_request",
                "error_description": "Missing code or state parameter",
            },
        )

    user_details = request.session.get("user_details")
    if not user_details:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_request",
                "error_description": "Missing session data",
            },
        )

    # Login-CSRF check: the state echoed back by the IdP must match the one
    # generated at authorize time and stored in the session. Without this the
    # check below would compare the callback's own state against itself.
    idp_state = user_details.get("idp_state")
    if not idp_state or not hmac.compare_digest(str(idp_state), str(state)):
        logger.warning("OAuth callback state mismatch - possible CSRF attempt")
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_request",
                "error_description": "State mismatch",
            },
        )

    try:
        token_set_from_code = (
            OAuth2Handler.get_access_token_from_authorization_code_flow(code, state)
        )
    except Exception as e:
        # The IdP may reject the code (expired, already redeemed, provider
        # outage) or the network may fail. Report a clean error instead of
        # leaking exception internals or crashing with an unhandled 500.
        logger.error(f"OAuth callback token exchange failed: {e}")
        raise HTTPException(
            status_code=502,
            detail={
                "error": "server_error",
                "error_description": "Token exchange with identity provider failed",
            },
        )

    logger.debug("Access token obtained successfully")

    if settings.USE_EXTERNAL_BROWSER_AUTH:
        access_token = token_set_from_code.get("access_token")
        if access_token and api_module is not None:
            api_module._local_development_token = access_token
            logger.info("Local development token stored successfully")

            return JSONResponse(
                status_code=200,
                content={
                    "message": "Authorization successful!",
                    "status": "Token stored for local development",
                    "instructions": "You can now close this browser tab and retry your API request",
                },
            )

    code_from_session = user_details.get("auth_code")
    state_from_session = user_details.get("state")
    redirect_uri_from_session = user_details.get("redirect_uri")

    if not code_from_session or not redirect_uri_from_session:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_request",
                "error_description": "Incomplete session data",
            },
        )

    await oauth_service.add_token_to_code(code_from_session, token_set_from_code)

    redirect_url = urlparse(redirect_uri_from_session)
    query_dict = {
        "code": code_from_session,
        "state": state_from_session,
    }
    redirect_url_str = f"{redirect_url.scheme}://{redirect_url.netloc}{redirect_url.path}?{urlencode(query_dict)}"
    return RedirectResponse(url=redirect_url_str, status_code=302)


async def handle_authorize(request: Request, oauth_service: OAuthService) -> Response:
    """Handle OAuth authorization endpoint."""
    try:
        query_params = dict(request.query_params)
        response_type = query_params.get("response_type")
        client_id = query_params.get("client_id")
        redirect_uri = query_params.get("redirect_uri")
        scope = query_params.get("scope")
        code_challenge = query_params.get("code_challenge")
        state = query_params.get("state")
        code_challenge_method = query_params.get("code_challenge_method")

        if not code_challenge or code_challenge_method != "S256":
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "invalid_request",
                    "error_description": "PKCE is required with S256 method",
                },
            )

        if not response_type or not client_id or not redirect_uri:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "invalid_request",
                    "error_description": "Missing required parameters",
                },
            )

        if response_type != "code":
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "unsupported_response_type",
                    "error_description": "Only authorization code flow is supported",
                },
            )

        # Authorize identifies the client by id only -- no client secret is
        # (or may be) presented at this step in the auth-code + PKCE flow, so
        # this is a lookup, not an authentication. Secret enforcement happens
        # at the token endpoint via validate_client().
        client = await oauth_service.resolve_client(client_id)
        if not client:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "invalid_client",
                    "error_description": "Invalid client_id",
                },
            )

        if redirect_uri not in client["redirect_uris"]:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "invalid_request",
                    "error_description": "Invalid redirect_uri",
                },
            )

        # Build the IdP authorization URL before mutating anything: if URL
        # generation fails, no authorization code is created and the
        # session is left untouched, instead of a half-populated session
        # (and an orphaned code) behind a 500.
        authorization_url, idp_state = OAuth2Handler.get_authorization_url()

        # Generate authorization code
        auth_code = await oauth_service.create_authorization_code(
            client_id,
            redirect_uri,
            scope,
            code_challenge,
            code_challenge_method,
            state or "",
        )

        request.session["user_details"] = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": scope,
            "code_challenge": code_challenge,
            "code_challenge_method": code_challenge_method,
            "auth_code": auth_code,
            "state": state,
            # Persist the IdP-generated state so the callback can verify
            # the state echoed back by the IdP (login-CSRF protection).
            "idp_state": idp_state,
        }

        return RedirectResponse(url=authorization_url, status_code=302)

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"OAuth authorize error: {e}")
        raise HTTPException(
            status_code=500,
            detail={
                "error": "server_error",
                "error_description": "Internal server error",
            },
        )


async def parse_token_request(request: Request) -> Dict[str, Any]:
    """Parse token request data from form or JSON."""
    content_type = request.headers.get("content-type", "")

    try:
        if content_type and content_type.startswith("application/json"):
            return await request.json()
        else:
            # Handle form data
            form_data = await request.form()
            return dict(form_data)
    except Exception as e:
        logger.error(f"Request parsing error: {e}")
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_request",
                "error_description": "Invalid request format",
            },
        )


async def handle_token(request: Request, oauth_service: OAuthService) -> Dict[str, Any]:
    """Handle OAuth token endpoint with Pydantic validation."""
    try:
        # Parse request data
        request_data = await parse_token_request(request)
        grant_type = request_data.get("grant_type")

        if not grant_type:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "invalid_request",
                    "error_description": "Missing grant_type",
                },
            )

        # Route to appropriate handler based on grant type
        if grant_type == "authorization_code":
            try:
                auth_code_request = AuthorizationCodeTokenRequest(**request_data)
                # Log only non-sensitive identifiers: the full request repr
                # would include client_secret, code, and code_verifier.
                logger.info(
                    "Token request: grant_type=%s client_id=%s",
                    auth_code_request.grant_type,
                    auth_code_request.client_id,
                )
                return await handle_authorization_code_grant(
                    auth_code_request, oauth_service
                )
            except ValidationError as e:
                raise HTTPException(
                    status_code=400,
                    detail={
                        "error": "invalid_request",
                        "error_description": f"Invalid authorization_code request: {str(e)}",
                    },
                )
        elif grant_type == "refresh_token":
            try:
                refresh_request = RefreshTokenRequest(**request_data)
                return await handle_refresh_token_grant_pydantic(
                    refresh_request, oauth_service
                )
            except ValidationError as e:
                raise HTTPException(
                    status_code=400,
                    detail={
                        "error": "invalid_request",
                        "error_description": f"Invalid refresh_token request: {str(e)}",
                    },
                )
        elif grant_type == "client_credentials":
            try:
                credentials_request = ClientCredentialsTokenRequest(**request_data)
                return await handle_client_credentials_grant_pydantic(
                    credentials_request, oauth_service
                )
            except ValidationError as e:
                raise HTTPException(
                    status_code=400,
                    detail={
                        "error": "invalid_request",
                        "error_description": f"Invalid client_credentials request: {str(e)}",
                    },
                )
        else:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "unsupported_grant_type",
                    "error_description": f"Grant type '{grant_type}' not supported",
                },
            )

    except HTTPException:
        # Re-raise HTTP exceptions
        raise
    except Exception as e:
        logger.error(f"Token handling error: {e}")
        raise HTTPException(
            status_code=500,
            detail={
                "error": "server_error",
                "error_description": "Internal server error",
            },
        )


async def handle_authorization_code_grant(
    token_request: AuthorizationCodeTokenRequest, oauth_service: OAuthService
) -> Dict[str, Any]:
    """Handle authorization code grant with Pydantic validation."""
    # Consume the authorization code atomically (fetch-and-delete in one
    # statement), so concurrent redemptions of the same code cannot both
    # succeed -- the former validate-then-delete sequence left a window
    # in which both callers passed validation.
    code_data = await oauth_service.consume_authorization_code(token_request.code)

    if not code_data:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_grant",
                "error_description": "Invalid or expired authorization code",
            },
        )

    # Validate client credentials. Cursor compatibility mode only relaxes
    # the requirement that a client identify itself at all (Cursor's OAuth2
    # client never sends client_id/client_secret): a client_id presented
    # under Cursor mode is still authenticated, so the relaxation cannot be
    # used to bypass a client_secret check for a client that does send one.
    if token_request.client_id is not None:
        client = await oauth_service.validate_client(
            token_request.client_id, token_request.client_secret
        )
        if not client:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "invalid_client",
                    "error_description": "Invalid client credentials",
                },
            )
    elif not settings.COMPATIBLE_WITH_CURSOR:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_client",
                "error_description": "Client ID is required",
            },
        )

    # Bind the code to the client it was issued to (RFC 6749 §4.1.3): a
    # valid code presented by a different client is rejected. When the
    # client does not identify itself (Cursor compatibility mode) there is
    # nothing to bind and the check is skipped.
    if token_request.client_id is not None and token_request.client_id != code_data.get(
        "client_id"
    ):
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_grant",
                "error_description": (
                    "Authorization code was issued to a different client"
                ),
            },
        )

    # Verify redirect URI matches
    if token_request.redirect_uri != code_data["redirect_uri"]:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_grant",
                "error_description": "Redirect URI mismatch",
            },
        )

    # Verify PKCE. code_verifier is a mandatory field on the request model
    # even in Cursor compatibility mode (Cursor sends one, just not one
    # that corresponds to a real PKCE challenge), so this cannot be
    # tightened the way the client-authentication check above was: Cursor's
    # flow does not do PKCE at all. COMPATIBLE_WITH_CURSOR is therefore a
    # deliberately reduced-security mode -- see docs/authentication.md --
    # and must only be enabled for trusted/local deployments.
    if not settings.COMPATIBLE_WITH_CURSOR:
        if not verify_code_challenge(
            token_request.code_verifier, code_data["code_challenge"]
        ):
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "invalid_grant",
                    "error_description": "Invalid code verifier",
                },
            )

    # Return OAuth response with IdP tokens if available
    oauth_response = {
        "access_token": "oauth_access_token_placeholder",
        "token_type": "Bearer",
        "expires_in": 3600,
        "scope": code_data.get("scope", "read"),
    }

    # Include IdP tokens if available from the code
    idp_tokens = code_data.get("idp_token") or {}
    if idp_tokens:
        oauth_response["access_token"] = idp_tokens.get(
            "access_token", oauth_response["access_token"]
        )
        idp_refresh_token = idp_tokens.get("refresh_token")
        if idp_refresh_token:
            oauth_response["refresh_token"] = idp_refresh_token
            # Persist the IdP refresh token so the refresh grant can
            # exchange it later. Nothing was stored before, so the refresh
            # grant could never refresh anything and always fell through
            # to a placeholder response.
            await oauth_service.store_idp_refresh_token(
                code_data["client_id"],
                idp_refresh_token,
                code_data.get("scope"),
            )

    return oauth_response


async def handle_refresh_token_grant_pydantic(
    token_request: RefreshTokenRequest, oauth_service: OAuthService
) -> Dict[str, Any]:
    """Handle refresh token grant with Pydantic validation."""
    # Validate refresh token
    refresh_data = await oauth_service.validate_refresh_token(
        token_request.refresh_token
    )
    if not refresh_data:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_grant",
                "error_description": "Invalid or expired refresh token",
            },
        )

    # Validate client credentials. Cursor compatibility mode only relaxes
    # the requirement that a client identify itself at all; a client_id
    # presented under Cursor mode is still authenticated.
    if token_request.client_id is not None:
        client = await oauth_service.validate_client(
            token_request.client_id, token_request.client_secret
        )
        if not client:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "invalid_client",
                    "error_description": "Invalid client credentials",
                },
            )
    elif not settings.COMPATIBLE_WITH_CURSOR:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_client",
                "error_description": "Client ID is required",
            },
        )

    # Bind the refresh token to the client it was issued to (RFC 6749 §6):
    # presenting it from a different client is rejected. Skipped when the
    # client does not identify itself (Cursor compatibility mode).
    if (
        token_request.client_id is not None
        and token_request.client_id != refresh_data.get("client_id")
    ):
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_grant",
                "error_description": "Refresh token was issued to a different client",
            },
        )

    # Exchange the IdP refresh token stored at authorization-code time.
    idp_refresh_token = refresh_data.get("idp_refresh_token")
    if not idp_refresh_token:
        # Nothing to exchange (legacy row stored before the linkage
        # existed): the client must re-authenticate. Returning a
        # placeholder token here would hand the client a credential that
        # works with nothing.
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_grant",
                "error_description": "Refresh token cannot be exchanged; re-authentication required",
            },
        )

    try:
        idp_token_response = OAuth2Handler.get_access_token_from_refresh_token(
            idp_refresh_token
        )
    except Exception as e:
        logger.error(f"Failed to refresh token with identity provider: {e}")
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_grant",
                "error_description": "Refresh failed; re-authentication required",
            },
        ) from e

    new_access_token = idp_token_response.get("access_token")
    if not new_access_token:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_grant",
                "error_description": "Refresh failed; re-authentication required",
            },
        )

    oauth_response = {
        "access_token": new_access_token,
        "token_type": "Bearer",
        "expires_in": idp_token_response.get("expires_in", 3600),
        "scope": token_request.scope or refresh_data.get("scope", "read"),
    }

    # Rotate: the IdP issues a new refresh token; persist it and
    # invalidate the presented one so it cannot be replayed. If the IdP
    # does not rotate, the stored row stays valid for the next refresh.
    new_idp_refresh_token = idp_token_response.get("refresh_token")
    if new_idp_refresh_token:
        oauth_response["refresh_token"] = new_idp_refresh_token
        rotated = await oauth_service.rotate_refresh_token(
            token_request.refresh_token,
            refresh_data["client_id"],
            new_idp_refresh_token,
            refresh_data.get("scope"),
        )
        if not rotated:
            # The old refresh token was already consumed (a concurrent
            # refresh of the same token won the race) or the rotated pair
            # could not be persisted: refuse to hand out a second live
            # credential. The client must re-authenticate.
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "invalid_grant",
                    "error_description": (
                        "Refresh token was already used; re-authentication required"
                    ),
                },
            )

    return oauth_response


async def handle_client_credentials_grant_pydantic(
    token_request: ClientCredentialsTokenRequest, oauth_service: OAuthService
) -> Dict[str, Any]:
    """Handle client credentials grant with Pydantic validation."""
    # Validate client credentials. Cursor compatibility mode only relaxes
    # the requirement that a client identify itself at all; a client_id
    # presented under Cursor mode is still authenticated.
    if token_request.client_id is not None:
        client = await oauth_service.validate_client(
            token_request.client_id, token_request.client_secret
        )
        if not client:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "invalid_client",
                    "error_description": "Invalid client credentials",
                },
            )
    elif not settings.COMPATIBLE_WITH_CURSOR:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_client",
                "error_description": "Client ID is required",
            },
        )

    # Generate access token for client credentials flow
    return {
        "access_token": "client_credentials_access_token_placeholder",
        "token_type": "Bearer",
        "expires_in": 3600,
        "scope": token_request.scope or "client",
    }


async def handle_register(
    request: Request, oauth_service: OAuthService
) -> ClientRegistrationResponse:
    """Handle OAuth client registration with Pydantic validation."""
    try:
        # Parse and validate request
        body = await request.json()
        registration_request = ClientRegistrationRequest(**body)

        # Register client using OAuth service
        client_response = await oauth_service.register_client(
            registration_request.client_name,
            registration_request.redirect_uris,
            registration_request.grant_types,
            registration_request.response_types,
            registration_request.scope,
        )

        return ClientRegistrationResponse(**client_response)

    except ValidationError as e:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_request",
                "error_description": f"Invalid registration request: {str(e)}",
            },
        )
    except Exception as e:
        logger.error(f"Client registration error: {e}")
        raise HTTPException(
            status_code=500,
            detail={
                "error": "server_error",
                "error_description": "Internal server error",
            },
        )


async def handle_introspect(
    request: Request, oauth_service: OAuthService
) -> Dict[str, Any]:
    """Handle OAuth token introspection."""
    try:
        # Handle different content types
        content_type = request.headers.get("content-type", "")

        if content_type and content_type.startswith("application/json"):
            form_dict = await request.json()
        else:
            try:
                form_data = await request.form()
                form_dict = dict(form_data)
            except Exception:
                # Fallback to query params
                form_dict = dict(request.query_params)

        token = form_dict.get("token")
        token = token if isinstance(token, str) else None

        if not token:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "invalid_request",
                    "error_description": "Missing token parameter",
                },
            )

        # Validate client authentication
        auth_header = request.headers.get("authorization")
        client_id = None
        client_secret = None

        if auth_header and auth_header.startswith("Basic "):
            try:
                credentials = base64.b64decode(auth_header[6:]).decode("utf-8")
                client_id, client_secret = credentials.split(":", 1)
            except (ValueError, UnicodeDecodeError):
                raise HTTPException(
                    status_code=401,
                    detail={
                        "error": "invalid_client",
                        "error_description": "Invalid client credentials",
                    },
                )
        else:
            raw_client_id = form_dict.get("client_id")
            raw_client_secret = form_dict.get("client_secret")
            # A multipart form field can technically carry an uploaded file
            # instead of plain text; neither is ever a valid credential.
            client_id = raw_client_id if isinstance(raw_client_id, str) else None
            client_secret = (
                raw_client_secret if isinstance(raw_client_secret, str) else None
            )

        if client_id is None:
            raise HTTPException(
                status_code=401,
                detail={
                    "error": "invalid_client",
                    "error_description": "Invalid client credentials",
                },
            )

        client = await oauth_service.validate_client(client_id, client_secret)
        if not client:
            raise HTTPException(
                status_code=401,
                detail={
                    "error": "invalid_client",
                    "error_description": "Invalid client credentials",
                },
            )

        introspection_result = OAuth2Handler.introspect_token(token)
        return introspection_result

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"OAuth introspect error: {e}")
        raise HTTPException(
            status_code=500,
            detail={
                "error": "server_error",
                "error_description": "Internal server error",
            },
        )


async def handle_revoke(request: Request, oauth_service: OAuthService) -> Response:
    """Handle OAuth token revocation (RFC 7009).

    Always responds 200 -- even for an unknown or already-invalid token --
    so the endpoint cannot be used to probe token validity. Client
    authentication is optional (discovery advertises ``none``); when
    credentials are supplied they are validated like every other endpoint.

    Revocation is local-only: refresh tokens are deleted from storage,
    while access tokens stay active at the IdP until they expire (liveness
    is delegated to introspection). The 200 body says so explicitly.
    """
    try:
        # Handle different content types (mirrors handle_introspect).
        content_type = request.headers.get("content-type", "")

        if content_type and content_type.startswith("application/json"):
            form_dict = await request.json()
        else:
            try:
                form_data = await request.form()
                form_dict = dict(form_data)
            except Exception:
                # Fallback to query params
                form_dict = dict(request.query_params)

        token = form_dict.get("token")
        token = token if isinstance(token, str) else None

        if not token:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "invalid_request",
                    "error_description": "Missing token parameter",
                },
            )

        raw_hint = form_dict.get("token_type_hint")
        token_type_hint = raw_hint if isinstance(raw_hint, str) else None

        # Optional client authentication. Discovery advertises
        # client_secret_basic / client_secret_post / none, so an unauthenticated
        # request is allowed; supplied credentials must still be valid.
        auth_header = request.headers.get("authorization")
        if auth_header and auth_header.startswith("Basic "):
            try:
                credentials = base64.b64decode(auth_header[6:]).decode("utf-8")
                client_id, client_secret = credentials.split(":", 1)
            except (ValueError, UnicodeDecodeError):
                raise HTTPException(
                    status_code=401,
                    detail={
                        "error": "invalid_client",
                        "error_description": "Invalid client credentials",
                    },
                )
            if not await oauth_service.validate_client(client_id, client_secret):
                raise HTTPException(
                    status_code=401,
                    detail={
                        "error": "invalid_client",
                        "error_description": "Invalid client credentials",
                    },
                )
        else:
            raw_client_id = form_dict.get("client_id")
            raw_client_secret = form_dict.get("client_secret")
            # A multipart form field can technically carry an uploaded file
            # instead of plain text; neither is ever a valid credential.
            client_id = raw_client_id if isinstance(raw_client_id, str) else None
            client_secret = (
                raw_client_secret if isinstance(raw_client_secret, str) else None
            )
            if client_id is not None:
                if not await oauth_service.validate_client(client_id, client_secret):
                    raise HTTPException(
                        status_code=401,
                        detail={
                            "error": "invalid_client",
                            "error_description": "Invalid client credentials",
                        },
                    )

        await oauth_service.revoke_token(token, token_type_hint)
        # RFC 7009: always 200, regardless of whether the token existed
        # (no validity oracle -- the body is static). State explicitly
        # that revocation is local-only: access tokens are validated
        # against the IdP via introspection and are not revoked there.
        return JSONResponse(
            status_code=200,
            content={
                "note": (
                    "Revocation applies to tokens stored on this server "
                    "(refresh tokens). Access tokens are validated against "
                    "the identity provider via introspection and are not "
                    "revoked there; they remain active until they expire."
                )
            },
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"OAuth revoke error: {e}")
        raise HTTPException(
            status_code=500,
            detail={
                "error": "server_error",
                "error_description": "Internal server error",
            },
        )
