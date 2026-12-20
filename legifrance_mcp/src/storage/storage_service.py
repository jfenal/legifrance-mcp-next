"""PostgreSQL storage service for the Legifrance MCP Server."""

import json
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import asyncpg

from legifrance_mcp.utils.pylogger import get_python_logger

logger = get_python_logger()


class StorageService:
    """PostgreSQL storage service for persistent data storage.

    This service provides direct PostgreSQL storage functionality without
    abstraction layers. It will fail if PostgreSQL cannot be connected to.
    """

    # Expired authorization codes and tokens are purged lazily: at most
    # once per interval, driven by the read/redemption paths below (plus
    # once at startup), so the tables cannot grow without bound.
    PURGE_INTERVAL_SECONDS = 3600.0

    def __init__(
        self,
        host: str = "localhost",
        port: int = 5432,
        database: str = "postgres",
        username: str = "postgres",
        password: str = "",
        pool_size: int = 10,
        max_connections: int = 20,
    ):
        """Initialize the PostgreSQL storage service.

        Args:
            host: PostgreSQL host
            port: PostgreSQL port
            database: Database name
            username: Database username
            password: Database password
            pool_size: Minimum pool size
            max_connections: Maximum pool size
        """
        self.host = host
        self.port = port
        self.database = database
        self.username = username
        self.password = password
        self.pool_size = pool_size
        self.max_connections = max_connections
        self.pool: Optional[asyncpg.Pool] = None
        self._last_purge: float = 0.0

    async def connect(self) -> None:
        """Establish connection pool to PostgreSQL."""
        try:
            # Connection parameters are passed separately rather than
            # interpolated into a DSN string: a password containing '@',
            # ':', or '/' would otherwise silently corrupt the URL.
            self.pool = await asyncpg.create_pool(
                host=self.host,
                port=self.port,
                user=self.username,
                password=self.password,
                database=self.database,
                min_size=self.pool_size,
                max_size=self.max_connections,
                command_timeout=30,
            )

            # Create the storage table if it doesn't exist
            await self._create_table()

            # Clean up any rows that expired while the server was down.
            await self.purge_expired()

            logger.info("Storage service connected to PostgreSQL")

        except Exception as e:
            logger.error(f"Failed to connect to PostgreSQL: {e}")
            raise ConnectionError(f"PostgreSQL connection failed: {e}")

    async def disconnect(self) -> None:
        """Close PostgreSQL connection pool."""
        if self.pool:
            await self.pool.close()
            self.pool = None
            logger.info("Storage service disconnected from PostgreSQL")

    async def is_healthy(self) -> bool:
        """Check if PostgreSQL is healthy."""
        try:
            if not self.pool:
                return False

            async with self.pool.acquire() as conn:
                await conn.execute("SELECT 1")
            return True

        except Exception as e:
            logger.warning(f"PostgreSQL health check failed: {e}")
            return False

    async def _create_table(self) -> None:
        """Create OAuth-specific tables."""
        if not self.pool:
            raise RuntimeError("Not connected to PostgreSQL")

        async with self.pool.acquire() as conn:
            # OAuth Clients table
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS oauth_clients (
                    client_id VARCHAR(255) PRIMARY KEY,
                    client_secret VARCHAR(255) NOT NULL,
                    client_name VARCHAR(255) NOT NULL,
                    redirect_uris JSONB NOT NULL,
                    grant_types JSONB NOT NULL,
                    response_types JSONB NOT NULL,
                    scope VARCHAR(255) NOT NULL,
                    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
                    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),

                    -- Unique constraint for client name + redirect URIs combination
                    CONSTRAINT unique_client_name_redirect UNIQUE (client_name, redirect_uris)
                )
            """)

            # Authorization Codes table
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS oauth_authorization_codes (
                    code VARCHAR(255) PRIMARY KEY,
                    client_id VARCHAR(255) NOT NULL,
                    redirect_uri VARCHAR(500) NOT NULL,
                    scope VARCHAR(255),
                    code_challenge VARCHAR(255) NOT NULL,
                    code_challenge_method VARCHAR(10) NOT NULL,
                    idp_token JSONB,
                    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
                    state VARCHAR(255),
                    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),

                    FOREIGN KEY (client_id) REFERENCES oauth_clients(client_id) ON DELETE CASCADE
                )
            """)

            # Access Tokens table
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS oauth_access_tokens (
                    token VARCHAR(255) PRIMARY KEY,
                    client_id VARCHAR(255) NOT NULL,
                    scope VARCHAR(255),
                    token_type VARCHAR(50) DEFAULT 'Bearer',
                    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
                    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),

                    FOREIGN KEY (client_id) REFERENCES oauth_clients(client_id) ON DELETE CASCADE
                )
            """)

            # Refresh Tokens table
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS oauth_refresh_tokens (
                    token VARCHAR(255) PRIMARY KEY,
                    client_id VARCHAR(255) NOT NULL,
                    access_token VARCHAR(255),
                    scope VARCHAR(255),
                    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
                    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),

                    FOREIGN KEY (client_id) REFERENCES oauth_clients(client_id) ON DELETE CASCADE,
                    FOREIGN KEY (access_token) REFERENCES oauth_access_tokens(token) ON DELETE SET NULL
                )
            """)

            # Create useful indexes
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_auth_codes_expires ON oauth_authorization_codes (expires_at)"
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_access_tokens_expires ON oauth_access_tokens (expires_at)"
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_refresh_tokens_expires ON oauth_refresh_tokens (expires_at)"
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_client_name ON oauth_clients (client_name)"
            )

            # Migrations for schemas created before the IdP-token linkage
            # existed and before the columns lost their template names.
            # CREATE TABLE IF NOT EXISTS never touches existing tables, so
            # these run on every startup and are no-ops once applied.

            # The refresh grant exchanges the IdP refresh token stored
            # here; without the column the grant can never refresh
            # anything. Older schemas carry the template's snowflake-named
            # column, so rename it in place; schemas old enough to have
            # neither name get the column under its final name.
            await conn.execute(
                """
                DO $$
                BEGIN
                    IF EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name = 'oauth_authorization_codes'
                          AND column_name = 'snowflake_token'
                    ) THEN
                        ALTER TABLE oauth_authorization_codes
                            RENAME COLUMN snowflake_token TO idp_token;
                    ELSIF NOT EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name = 'oauth_authorization_codes'
                          AND column_name = 'idp_token'
                    ) THEN
                        ALTER TABLE oauth_authorization_codes
                            ADD COLUMN idp_token JSONB;
                    END IF;
                    IF EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name = 'oauth_refresh_tokens'
                          AND column_name = 'snowflake_refresh_token'
                    ) THEN
                        ALTER TABLE oauth_refresh_tokens
                            RENAME COLUMN snowflake_refresh_token
                            TO idp_refresh_token;
                    ELSIF NOT EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name = 'oauth_refresh_tokens'
                          AND column_name = 'idp_refresh_token'
                    ) THEN
                        ALTER TABLE oauth_refresh_tokens
                            ADD COLUMN idp_refresh_token VARCHAR(255);
                    END IF;
                END
                $$;
                """
            )

            # The access_token FK required a row in oauth_access_tokens that
            # this server never creates (tokens are issued by the IdP, not
            # here), so storing a refresh token alongside an access token
            # reference always failed. The linkage carries no information
            # the refresh flow uses; drop it.
            await conn.execute(
                "ALTER TABLE oauth_refresh_tokens "
                "DROP CONSTRAINT IF EXISTS oauth_refresh_tokens_access_token_fkey"
            )

            logger.info("OAuth database tables created successfully")

    async def get_status(self) -> Dict[str, Any]:
        """Get storage service status."""
        try:
            is_healthy = await self.is_healthy()

            status = {
                "type": "postgresql",
                "healthy": is_healthy,
                "host": self.host,
                "port": self.port,
                "database": self.database,
            }

            if is_healthy and self.pool:
                status["pool_size"] = self.pool.get_size()
                status["pool_max_size"] = self.max_connections

            return status

        except Exception as e:
            logger.error(f"Failed to get storage status: {e}")
            return {"type": "postgresql", "healthy": False, "error": str(e)}

    @staticmethod
    def _canonical_uris(redirect_uris: List[str]) -> str:
        """Serialize redirect URIs deterministically.

        JSONB preserves array order, so ``[a, b]`` and ``[b, a]`` would be
        different values (and different UNIQUE-constraint entries) unless
        the list is canonicalized before serialization.
        """
        return json.dumps(sorted(redirect_uris))

    async def get_client_by_name_and_redirect_uris(
        self, client_name: str, redirect_uris: List[str]
    ) -> Optional[Dict[str, Any]]:
        """Find an existing client by name and redirect URIs."""
        try:
            if not self.pool:
                return None

            async with self.pool.acquire() as conn:
                result = await conn.fetchrow(
                    """
                    SELECT client_id, client_secret, client_name, redirect_uris,
                           grant_types, response_types, scope, created_at
                    FROM oauth_clients
                    WHERE client_name = $1 AND redirect_uris = $2
                """,
                    client_name,
                    self._canonical_uris(redirect_uris),
                )

                if result:
                    return {
                        "id": result["client_id"],
                        "secret": result["client_secret"],
                        "name": result["client_name"],
                        "redirect_uris": json.loads(result["redirect_uris"]),
                        "grant_types": json.loads(result["grant_types"]),
                        "response_types": json.loads(result["response_types"]),
                        "scope": result["scope"],
                        "created_at": result["created_at"].timestamp(),
                    }
                return None

        except Exception as e:
            logger.error(f"Failed to get client by name and redirect URIs: {e}")
            return None

    async def store_client(self, client_data: Dict[str, Any]) -> bool:
        """Store a new OAuth client."""
        try:
            if not self.pool:
                return False

            async with self.pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO oauth_clients
                    (client_id, client_secret, client_name, redirect_uris, grant_types, response_types, scope)
                    VALUES ($1, $2, $3, $4, $5, $6, $7)
                """,
                    client_data["id"],
                    client_data["secret"],
                    client_data["name"],
                    json.dumps(client_data["redirect_uris"]),
                    json.dumps(client_data["grant_types"]),
                    json.dumps(client_data["response_types"]),
                    client_data["scope"],
                )

                logger.info(f"Storing client: {client_data['id']}")
                return True

        except Exception as e:
            logger.error(f"Failed to store client: {e}")
            return False

    async def register_client(
        self, client_data: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """Register a client atomically.

        Insert-or-return-existing in a single statement: a concurrent
        registration of the same client name + redirect URIs hits the
        UNIQUE constraint, does nothing, and re-fetches the winning row
        instead of failing with a swallowed constraint violation. Returns
        the stored (or pre-existing) client row, or None on failure.
        """
        try:
            if not self.pool:
                return None

            canonical_uris = self._canonical_uris(client_data["redirect_uris"])

            async with self.pool.acquire() as conn:
                row = await conn.fetchrow(
                    """
                    INSERT INTO oauth_clients
                    (client_id, client_secret, client_name, redirect_uris, grant_types, response_types, scope)
                    VALUES ($1, $2, $3, $4, $5, $6, $7)
                    ON CONFLICT (client_name, redirect_uris) DO NOTHING
                    RETURNING client_id, client_secret, client_name, redirect_uris,
                              grant_types, response_types, scope, created_at
                """,
                    client_data["id"],
                    client_data["secret"],
                    client_data["name"],
                    canonical_uris,
                    json.dumps(client_data["grant_types"]),
                    json.dumps(client_data["response_types"]),
                    client_data["scope"],
                )

                if row is None:
                    # Lost a registration race; fetch the row that won.
                    row = await conn.fetchrow(
                        """
                        SELECT client_id, client_secret, client_name, redirect_uris,
                               grant_types, response_types, scope, created_at
                        FROM oauth_clients
                        WHERE client_name = $1 AND redirect_uris = $2
                    """,
                        client_data["name"],
                        canonical_uris,
                    )

                if row is None:
                    return None

                return {
                    "id": row["client_id"],
                    "secret": row["client_secret"],
                    "name": row["client_name"],
                    "redirect_uris": json.loads(row["redirect_uris"]),
                    "grant_types": json.loads(row["grant_types"]),
                    "response_types": json.loads(row["response_types"]),
                    "scope": row["scope"],
                    "created_at": row["created_at"].timestamp(),
                }

        except Exception as e:
            logger.error(f"Failed to register client: {e}")
            return None

    async def get_client(self, client_id: str) -> Optional[Dict[str, Any]]:
        """Get a client by ID."""
        try:
            if not self.pool:
                return None

            async with self.pool.acquire() as conn:
                result = await conn.fetchrow(
                    """
                    SELECT client_id, client_secret, client_name, redirect_uris,
                           grant_types, response_types, scope, created_at
                    FROM oauth_clients
                    WHERE client_id = $1
                """,
                    client_id,
                )

                if result:
                    return {
                        "id": result["client_id"],
                        "secret": result["client_secret"],
                        "name": result["client_name"],
                        "redirect_uris": json.loads(result["redirect_uris"]),
                        "grant_types": json.loads(result["grant_types"]),
                        "response_types": json.loads(result["response_types"]),
                        "scope": result["scope"],
                        "created_at": result["created_at"].timestamp(),
                    }
                return None

        except Exception as e:
            logger.error(f"Failed to get client: {e}")
            return None

    async def store_authorization_code(
        self, code: str, code_data: Dict[str, Any]
    ) -> bool:
        """Store an authorization code."""
        try:
            if not self.pool:
                return False

            async with self.pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO oauth_authorization_codes
                    (code, client_id, redirect_uri, scope, code_challenge, code_challenge_method, expires_at, state)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                """,
                    code,
                    code_data["client_id"],
                    code_data["redirect_uri"],
                    code_data.get("scope"),
                    code_data["code_challenge"],
                    code_data["code_challenge_method"],
                    datetime.fromtimestamp(code_data["expires_at"], tz=timezone.utc),
                    code_data["state"],
                )
                return True

        except Exception as e:
            logger.error(f"Failed to store authorization code: {e}")
            return False

    async def get_authorization_code(self, code: str) -> Optional[Dict[str, Any]]:
        """Get authorization code data."""
        try:
            if not self.pool:
                return None

            async with self.pool.acquire() as conn:
                result = await conn.fetchrow(
                    """
                    SELECT code, client_id, redirect_uri, scope, code_challenge,
                           code_challenge_method, idp_token, expires_at, state
                    FROM oauth_authorization_codes
                    WHERE code = $1
                """,
                    code,
                )

                if result:
                    return {
                        "client_id": result["client_id"],
                        "redirect_uri": result["redirect_uri"],
                        "scope": result["scope"],
                        "code_challenge": result["code_challenge"],
                        "code_challenge_method": result["code_challenge_method"],
                        "idp_token": json.loads(result["idp_token"])
                        if result["idp_token"]
                        else None,
                        "expires_at": result["expires_at"].timestamp(),
                        "state": result["state"],
                    }
                return None

        except Exception as e:
            logger.error(f"Failed to get authorization code: {e}")
            return None

    async def consume_authorization_code(self, code: str) -> Optional[Dict[str, Any]]:
        """Atomically fetch and delete an unexpired authorization code.

        A single ``DELETE ... RETURNING`` statement, so concurrent
        redemptions of the same code cannot both succeed: exactly one
        caller receives the code data and every other caller (or a later
        redemption) gets None. Returns the code data, or None if the code
        is unknown, expired, or was already consumed.
        """
        try:
            if not self.pool:
                return None

            # Lazy purge: keeps expired codes from accumulating between
            # redemptions at negligible cost (interval-gated).
            await self.purge_expired_if_stale()

            async with self.pool.acquire() as conn:
                result = await conn.fetchrow(
                    """
                    DELETE FROM oauth_authorization_codes
                    WHERE code = $1 AND expires_at > NOW()
                    RETURNING client_id, redirect_uri, scope, code_challenge,
                              code_challenge_method, idp_token, expires_at, state
                """,
                    code,
                )

                if result is None:
                    return None

                return {
                    "client_id": result["client_id"],
                    "redirect_uri": result["redirect_uri"],
                    "scope": result["scope"],
                    "code_challenge": result["code_challenge"],
                    "code_challenge_method": result["code_challenge_method"],
                    "idp_token": json.loads(result["idp_token"])
                    if result["idp_token"]
                    else None,
                    "expires_at": result["expires_at"].timestamp(),
                    "state": result["state"],
                }

        except Exception as e:
            logger.error(f"Failed to consume authorization code: {e}")
            return None

    async def update_authorization_code_token(
        self, code: str, idp_token: Dict[str, Any]
    ) -> bool:
        """Attach the IdP's token set to an authorization code."""
        try:
            if not self.pool:
                return False

            async with self.pool.acquire() as conn:
                await conn.execute(
                    """
                    UPDATE oauth_authorization_codes
                    SET idp_token = $2
                    WHERE code = $1
                """,
                    code,
                    json.dumps(idp_token),
                )
                return True

        except Exception as e:
            logger.error(f"Failed to update authorization code: {e}")
            return False

    async def delete_authorization_code(self, code: str) -> bool:
        """Delete an authorization code."""
        try:
            if not self.pool:
                return False

            async with self.pool.acquire() as conn:
                result = await conn.execute(
                    """
                    DELETE FROM oauth_authorization_codes WHERE code = $1
                """,
                    code,
                )
                return result != "DELETE 0"

        except Exception as e:
            logger.error(f"Failed to delete authorization code: {e}")
            return False

    async def store_access_token(self, token: str, token_data: Dict[str, Any]) -> bool:
        """Store an access token."""
        try:
            if not self.pool:
                return False

            async with self.pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO oauth_access_tokens
                    (token, client_id, scope, expires_at)
                    VALUES ($1, $2, $3, $4)
                """,
                    token,
                    token_data["client_id"],
                    token_data.get("scope"),
                    datetime.fromtimestamp(token_data["expires_at"], tz=timezone.utc),
                )
                return True

        except Exception as e:
            logger.error(f"Failed to store access token: {e}")
            return False

    async def get_access_token(self, token: str) -> Optional[Dict[str, Any]]:
        """Get access token data."""
        try:
            if not self.pool:
                return None

            async with self.pool.acquire() as conn:
                result = await conn.fetchrow(
                    """
                    SELECT token, client_id, scope, token_type, expires_at
                    FROM oauth_access_tokens
                    WHERE token = $1
                """,
                    token,
                )

                if result:
                    return {
                        "client_id": result["client_id"],
                        "scope": result["scope"],
                        "token_type": result["token_type"],
                        "expires_at": result["expires_at"].timestamp(),
                    }
                return None

        except Exception as e:
            logger.error(f"Failed to get access token: {e}")
            return None

    async def delete_access_token(self, token: str) -> bool:
        """Delete an access token."""
        try:
            if not self.pool:
                return False

            async with self.pool.acquire() as conn:
                result = await conn.execute(
                    """
                    DELETE FROM oauth_access_tokens WHERE token = $1
                """,
                    token,
                )
                return result != "DELETE 0"

        except Exception as e:
            logger.error(f"Failed to delete access token: {e}")
            return False

    async def store_refresh_token(self, token: str, token_data: Dict[str, Any]) -> bool:
        """Store a refresh token.

        ``token_data`` may carry ``idp_refresh_token``: the IdP refresh
        token this row belongs to, which the refresh grant exchanges for
        a new access token.
        """
        try:
            if not self.pool:
                return False

            async with self.pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO oauth_refresh_tokens
                    (token, client_id, access_token, scope, expires_at, idp_refresh_token)
                    VALUES ($1, $2, $3, $4, $5, $6)
                    ON CONFLICT (token) DO UPDATE SET
                        client_id = EXCLUDED.client_id,
                        access_token = EXCLUDED.access_token,
                        scope = EXCLUDED.scope,
                        expires_at = EXCLUDED.expires_at,
                        idp_refresh_token = EXCLUDED.idp_refresh_token
                """,
                    token,
                    token_data["client_id"],
                    token_data.get("access_token"),
                    token_data.get("scope"),
                    datetime.fromtimestamp(token_data["expires_at"], tz=timezone.utc),
                    token_data.get("idp_refresh_token"),
                )
                return True

        except Exception as e:
            logger.error(f"Failed to store refresh token: {e}")
            return False

    async def get_refresh_token(self, token: str) -> Optional[Dict[str, Any]]:
        """Get refresh token data."""
        try:
            if not self.pool:
                return None

            # Lazy purge: keeps expired refresh tokens from accumulating
            # between validations at negligible cost (interval-gated).
            await self.purge_expired_if_stale()

            async with self.pool.acquire() as conn:
                result = await conn.fetchrow(
                    """
                    SELECT token, client_id, access_token, scope, expires_at,
                           idp_refresh_token
                    FROM oauth_refresh_tokens
                    WHERE token = $1
                """,
                    token,
                )

                if result:
                    return {
                        "client_id": result["client_id"],
                        "access_token": result["access_token"],
                        "scope": result["scope"],
                        "expires_at": result["expires_at"].timestamp(),
                        "idp_refresh_token": result["idp_refresh_token"],
                    }
                return None

        except Exception as e:
            logger.error(f"Failed to get refresh token: {e}")
            return None

    async def delete_refresh_token(self, token: str) -> bool:
        """Delete a refresh token."""
        try:
            if not self.pool:
                return False

            async with self.pool.acquire() as conn:
                result = await conn.execute(
                    """
                    DELETE FROM oauth_refresh_tokens WHERE token = $1
                """,
                    token,
                )
                return result != "DELETE 0"

        except Exception as e:
            logger.error(f"Failed to delete refresh token: {e}")
            return False

    @staticmethod
    def _deleted_row_count(result: Any) -> int:
        """Parse the row count out of an asyncpg execute() status string."""
        try:
            return int(str(result).split()[-1])
        except (AttributeError, IndexError, ValueError):
            return 0

    async def purge_expired(self) -> Dict[str, int]:
        """Delete expired authorization codes and tokens.

        Returns the number of rows deleted per table. Nothing else prunes
        these tables, so without this they would grow without bound.
        """
        counts = {
            "authorization_codes": 0,
            "access_tokens": 0,
            "refresh_tokens": 0,
        }
        if not self.pool:
            return counts

        async with self.pool.acquire() as conn:
            counts["authorization_codes"] = self._deleted_row_count(
                await conn.execute(
                    "DELETE FROM oauth_authorization_codes WHERE expires_at < NOW()"
                )
            )
            counts["access_tokens"] = self._deleted_row_count(
                await conn.execute(
                    "DELETE FROM oauth_access_tokens WHERE expires_at < NOW()"
                )
            )
            counts["refresh_tokens"] = self._deleted_row_count(
                await conn.execute(
                    "DELETE FROM oauth_refresh_tokens WHERE expires_at < NOW()"
                )
            )

        return counts

    async def purge_expired_if_stale(self) -> None:
        """Purge expired rows at most once per PURGE_INTERVAL_SECONDS.

        Called from the read/redemption paths so the purge cost is paid
        lazily rather than on every operation.
        """
        now = time.monotonic()
        if self._last_purge and now - self._last_purge < self.PURGE_INTERVAL_SECONDS:
            return

        try:
            counts = await self.purge_expired()
            self._last_purge = now
            if any(counts.values()):
                logger.info(f"Purged expired OAuth rows: {counts}")
        except Exception as e:
            # A failed purge must never break the read that triggered it.
            logger.warning(f"Expired OAuth row purge failed: {e}")
