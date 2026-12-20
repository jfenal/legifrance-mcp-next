# Changelog

All notable changes to this project will be documented in this file.

This project uses [GitHub Releases](https://github.com/jfenal/legifrance-mcp-next/releases) for detailed changelogs. Release notes are auto-generated from merged pull request titles and labels.

## [Unreleased]

### Added

- File-based logging: `LOG_FILE_PATH` additionally writes full DEBUG-level logs to a file.
- Strict input validation for every tool (bounded page sizes, field allowlists) and shared result formatting for the search tools.
- OAuth hardening: atomic authorization-code consumption, refresh-token rotation, sliding-window rate limiting on tool calls, CSRF `state` validation, and idempotent storage migrations.
- `POST /auth/revoke` token revocation endpoint (RFC 7009), which OAuth discovery already advertised but which was not implemented: revoking a refresh token invalidates it for future refresh grants.

### Changed

- Storage schema: the IdP token columns dropped their template names (`snowflake_token` -> `idp_token`, `snowflake_refresh_token` -> `idp_refresh_token`), with an idempotent rename migration for existing databases.
- Logging configuration pruned to the dependencies this project actually uses; all logs go to stderr (stdout is reserved for the stdio JSON-RPC protocol channel).
- OAuth discovery and the authorization middleware no longer advertise template scopes or callback paths that do not exist.
- `legifrance_feedback` suggests filing issues against this repository.
- Project metadata (description, keywords, URLs) describes this project instead of the template it was derived from.
- README and AGENTS.md document the `ENABLE_AUTH` default (`True` in code, `False` in `.env.example`), the PostgreSQL requirement for HTTP-mode auth, and the `MCP_HOST=0.0.0.0` container binding, with pointers to `docs/authentication.md` and `docs/deployment.md`. `.env.example` gained a `SESSION_SECRET` entry.

### Fixed

- The stdio transport no longer risks corrupting the JSON-RPC channel with log output, and startup failures are reported cleanly instead of with a traceback.
- `get_article` disambiguates identical text IDs across versions.
- Pagination is honored consistently across the search tools.

## [0.1.0] - 2026-02-09

### Added

- Initial release of Legifrance MCP Server.
- MCP server implementation with FastMCP and FastAPI.
- OAuth integration with PostgreSQL-backed token storage.
- Multiple transport protocols: HTTP, SSE, streamable-HTTP.
- SSL/TLS support.
- Structured JSON logging with structlog.
- Pydantic-based configuration management.
- Containerized deployment with Red Hat UBI9 base image.
- OpenShift deployment support.
- Comprehensive test suite with 90% coverage floor.
- Pre-commit hooks: Ruff, MyPy, basedpyright, pydocstyle, Bandit, gitleaks.
- GitHub Actions CI workflows for tests and pre-commit.
