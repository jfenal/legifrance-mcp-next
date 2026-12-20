"""Pydantic models for OAuth request and response validation."""

from typing import Any, Optional

from pydantic import BaseModel, Field, field_validator

from legifrance_mcp.src.settings import settings

# Pydantic uses ... (Ellipsis) as a sentinel for "required field".
# When COMPATIBLE_WITH_CURSOR is True, client_id becomes optional (default=None).
_CLIENT_ID_DEFAULT: Any = (
    None if getattr(settings, "COMPATIBLE_WITH_CURSOR", False) else ...
)


class TokenRequestBase(BaseModel):
    """Base class for all token requests."""

    grant_type: str = Field(..., description="OAuth 2.0 grant type")

    client_id: Optional[str] = Field(
        _CLIENT_ID_DEFAULT,
        description="OAuth client identifier",
    )
    client_secret: Optional[str] = Field(None, description="OAuth client secret")


class AuthorizationCodeTokenRequest(TokenRequestBase):
    """Request model for authorization_code grant type."""

    grant_type: str = Field(
        "authorization_code", description="Must be 'authorization_code'"
    )
    code: str = Field(
        ..., description="Authorization code received from authorization server"
    )
    redirect_uri: str = Field(
        ..., description="Redirect URI used in authorization request"
    )
    code_verifier: str = Field(..., description="PKCE code verifier")


class RefreshTokenRequest(TokenRequestBase):
    """Request model for refresh_token grant type."""

    grant_type: str = Field("refresh_token", description="Must be 'refresh_token'")
    refresh_token: str = Field(..., description="The refresh token")
    scope: Optional[str] = Field(None, description="Optional scope for token refresh")


class ClientCredentialsTokenRequest(TokenRequestBase):
    """Request model for client_credentials grant type."""

    grant_type: str = Field(
        "client_credentials", description="Must be 'client_credentials'"
    )
    scope: Optional[str] = Field(
        None, description="Optional scope for client credentials flow"
    )


class ClientRegistrationRequest(BaseModel):
    """Request model for OAuth client registration."""

    client_name: str = Field(..., description="Human-readable name of the client")
    redirect_uris: list[str] = Field(..., description="Array of redirect URIs")
    grant_types: Optional[list[str]] = Field(
        default=["authorization_code", "refresh_token"],
        description="Array of OAuth 2.0 grant types",
    )
    response_types: Optional[list[str]] = Field(
        default=["code"], description="Array of OAuth 2.0 response types"
    )
    scope: Optional[str] = Field(
        default="read write", description="Space-separated list of scope values"
    )

    @field_validator("redirect_uris")
    @classmethod
    def validate_redirect_uris(cls, v: list[str]) -> list[str]:
        """Reject empty URI lists and entries that can never match.

        An empty list would register a client that can never complete a
        redirect, and empty entries can never match a redirect_uri.
        """
        if not v:
            raise ValueError("redirect_uris must not be empty")
        if any(not uri or not uri.strip() for uri in v):
            raise ValueError("redirect_uris must not contain empty entries")
        return v


class ClientRegistrationResponse(BaseModel):
    """Response model for successful client registration."""

    client_id: str = Field(..., description="The assigned client identifier")
    client_secret: str = Field(..., description="The assigned client secret")
    client_name: str = Field(..., description="Human-readable name of the client")
    redirect_uris: list[str] = Field(..., description="Array of redirect URIs")
    grant_types: list[str] = Field(..., description="Array of OAuth 2.0 grant types")
    response_types: list[str] = Field(
        ..., description="Array of OAuth 2.0 response types"
    )
    scope: str = Field(..., description="Space-separated list of scope values")
    client_id_issued_at: int = Field(..., description="Time when client ID was issued")
