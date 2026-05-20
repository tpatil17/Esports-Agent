"""
MCP server for Valorant esports data via Liquipedia.

Local (stdio):  python server.py
Cloud Run:      python server.py --transport sse

Environment variables:
  LIQUIPEDIA_API_KEY   Required. Your Liquipedia API key.
  MCP_API_KEY          Required in SSE mode. Bearer token clients must send.
  PORT                 Port to listen on in SSE mode (default: 8080).
"""

import os
import sys
import json
import logging
import argparse

import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

logging.basicConfig(
    level=logging.INFO,
    format="%(levelname)s %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stderr)],
)
logger = logging.getLogger("valorant-mcp")


from liquipedia_tools import (
    get_player_info as _player_info,
    get_player_stats as _player_stats,
    get_team_info as _team_info,
    get_team_roster as _team_roster,
    get_team_stats as _team_stats,
    get_tournament_matches as _tournament_matches,
)

mcp = FastMCP(
    "valorant-esports",
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


# ---------------------------------------------------------------------------
# Auth middleware
# ---------------------------------------------------------------------------

class APIKeyMiddleware:
    def __init__(self, app, api_key: str):
        self.app = app
        self._api_key = api_key

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        if scope.get("path") == "/health":
            await self.app(scope, receive, send)
            return

        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        auth = headers.get(b"authorization", b"").decode()

        if not auth.startswith("Bearer ") or auth[7:] != self._api_key:
            client = scope.get("client", ("unknown", 0))
            logger.warning(f"Rejected unauthenticated request from {client[0]}")
            body = json.dumps({"error": "Unauthorized"}).encode()
            await send({
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    [b"content-type", b"application/json"],
                    [b"content-length", str(len(body)).encode()],
                ],
            })
            await send({"type": "http.response.body", "body": body})
            return

        await self.app(scope, receive, send)


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

@mcp.tool()
def get_player_info(player_name: str) -> str:
    """
    Get structured background information about a Valorant player.

    Returns real name, nationality, region, birthdate, status, role, and earnings.
    Use this when the user asks about a player's background, profile, or career status.

    Args:
        player_name: Player's Liquipedia page name / IGN (e.g. "TenZ").
    """
    logger.info(f"get_player_info: player_name={player_name!r}")
    return _player_info(player_name)


@mcp.tool()
def get_team_info(team_name: str) -> str:
    """
    Get structured general information about a Valorant esports team.

    Returns region, location, status, creation/disband dates, and earnings.
    Use this when the user asks about a team's background or earnings history.

    Args:
        team_name: Team name as it appears on Liquipedia (e.g. "Sentinels").
    """
    logger.info(f"get_team_info: team_name={team_name!r}")
    return _team_info(team_name)


@mcp.tool()
def get_team_roster(team_name: str) -> str:
    """
    Get the current active player roster for a Valorant esports team.

    Returns each player's IGN, real name, role, and join date.
    Use this when the user asks who plays for a team or about team lineups.

    Args:
        team_name: Team name as it appears on Liquipedia (e.g. "Sentinels").
    """
    logger.info(f"get_team_roster: team_name={team_name!r}")
    return _team_roster(team_name)


@mcp.tool()
def get_tournament_matches(tournament_name: str, limit: int = 50) -> str:
    """
    Fetch and cache all match data for a Valorant tournament.

    Must be called before get_team_stats or get_player_stats so those tools
    have match data to work with. Call once per tournament.

    Args:
        tournament_name: Full tournament name as on Liquipedia
                         (e.g. "VALORANT Masters Santiago 2026").
        limit: Max number of matches to fetch (default 50).
    """
    logger.info(f"get_tournament_matches: tournament_name={tournament_name!r}")
    return _tournament_matches(tournament_name, limit)


@mcp.tool()
def get_team_stats(team_name: str) -> str:
    """
    Get a Valorant team's performance statistics from cached match data.

    Returns matches played, wins, losses, win rate, scorelines, and map veto summary.
    Requires get_tournament_matches to have been called first.
    Use this to evaluate or compare teams.

    Args:
        team_name: Team name exactly as it appears in match data (e.g. "Paper Rex").
    """
    logger.info(f"get_team_stats: team_name={team_name!r}")
    return _team_stats(team_name)


@mcp.tool()
def get_player_stats(player_name: str) -> str:
    """
    Get a Valorant player's performance statistics from cached match data.

    Returns avg kills, deaths, assists per map, KPR, ADR, KAST, and agent pick rates.
    Requires get_tournament_matches to have been called first.
    Use this when the user asks how well a player performs in recent tournaments.

    Args:
        player_name: Player's display name exactly as in match data (e.g. "Derke").
    """
    logger.info(f"get_player_stats: player_name={player_name!r}")
    return _player_stats(player_name)


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--transport",
        choices=["stdio", "sse"],
        default="stdio",
        help="stdio for local use, sse for cloud deployment (default: stdio)",
    )
    args = parser.parse_args()

    if args.transport == "stdio":
        logger.info("Starting in stdio mode...")
        mcp.run(transport="stdio")
    else:
        api_key = os.environ.get("MCP_API_KEY")
        if not api_key:
            logger.error("MCP_API_KEY environment variable is required in SSE mode")
            sys.exit(1)

        port = int(os.environ.get("PORT", 8080))
        logger.info(f"Starting in SSE mode on port {port}...")

        app = mcp.streamable_http_app()
        app.add_middleware(APIKeyMiddleware, api_key=api_key)

        uvicorn.run(app, host="0.0.0.0", port=port)
