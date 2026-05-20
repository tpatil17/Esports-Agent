"""
Liquipedia Valorant tools for the esports MCP server.
Requires LIQUIPEDIA_API_KEY environment variable.

Caching: SQLite at /tmp/cache.db (persists within a Cloud Run instance session).
Rate limiting: max 1 request per 65s to stay within Liquipedia's 60 req/hr limit.
"""

import os
import json
import time
import sqlite3
import threading
from datetime import datetime

import requests

_BASE_URL = "https://api.liquipedia.net/api/v3"
_WIKI = "valorant"
_ENDPOINT_PLAYERS = "/player"
_ENDPOINT_TEAMS = "/team"
_ENDPOINT_SQUAD = "/squadplayer"
_ENDPOINT_TOURNAMENTS = "/tournament"
_ENDPOINT_MATCHES = "/match"
_CACHE_DB = "/tmp/cache.db"
_REQUEST_DELAY = 65  # seconds between API calls
_TOURNAMENTS = [
    "VCT 2026: China Kickoff",
    "VCT 2026: Americas Kickoff",
    "VCT 2026: EMEA Kickoff",
    "VCT 2026: Pacific Kickoff",
    "VALORANT Masters Santiago 2026",
    "VCT 2026: China Stage 1",
]
# Thread-safe rate limiter
_last_request_time: float = 0.0
_rate_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Cache + HTTP helpers
# ---------------------------------------------------------------------------

def _headers() -> dict:
    api_key = os.environ.get("LIQUIPEDIA_API_KEY", "")
    return {
        "Authorization": f"Apikey {api_key}",
        "Accept": "application/json",
        "Accept-Encoding": "gzip",
        "User-Agent": "SDSU-LLM-Liquipedia-Project/1.0 (https://github.com/dominic-griffith/CS668-Project; dominicgriffith15@gmail.com)",
    }


_CACHE_SEED = "/app/cache_seed.db"


def _init_cache():
    import shutil
    if not os.path.exists(_CACHE_DB) and os.path.exists(_CACHE_SEED):
        shutil.copy2(_CACHE_SEED, _CACHE_DB)
    with sqlite3.connect(_CACHE_DB) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS cache (
                cache_key TEXT PRIMARY KEY,
                data TEXT NOT NULL
            )
        """)


def _cache_key(endpoint: str, params: dict) -> str:
    return json.dumps({"endpoint": endpoint, "params": params}, sort_keys=True)


def _raw_request(endpoint: str, params: dict) -> dict:
    """Make a rate-limited request to the Liquipedia API."""
    global _last_request_time

    with _rate_lock:
        elapsed = time.time() - _last_request_time
        if elapsed < _REQUEST_DELAY:
            time.sleep(_REQUEST_DELAY - elapsed)

        hdrs = _headers()
        import logging as _log
        _log.getLogger("valorant-mcp").info(
            f"API request → {endpoint} | User-Agent: {hdrs['User-Agent']} | params: {params}"
        )
        response = requests.get(
            f"{_BASE_URL}{endpoint}",
            headers=hdrs,
            params=params,
            timeout=15,
        )
        _log.getLogger("valorant-mcp").info(f"API response ← {response}")
        if response.status_code == 429:
            raise RuntimeError(
                "Liquipedia API rate limit reached (60 requests/hour). "
                "Please wait before making more requests."
            )
        response.raise_for_status()
        _last_request_time = time.time()
        return response.json()


def _get(endpoint: str, params: dict, force_refresh: bool = False) -> dict:
    """Cached Liquipedia request — hits API only on cache miss."""
    _init_cache()
    full_params = {"wiki": _WIKI, **params}  # wiki first, caller's dict untouched
    key = _cache_key(endpoint, full_params)

    with sqlite3.connect(_CACHE_DB) as conn:
        if not force_refresh:
            row = conn.execute(
                "SELECT data FROM cache WHERE cache_key = ?", (key,)
            ).fetchone()
            if row:
                return json.loads(row[0])

        data = _raw_request(endpoint, full_params)
        conn.execute(
            "INSERT OR REPLACE INTO cache (cache_key, data) VALUES (?, ?)",
            (key, json.dumps(data)),
        )
        return data


def _get_cached_matches() -> list[dict]:
    """Return all match records stored in the cache."""
    _init_cache()
    matches = []
    with sqlite3.connect(_CACHE_DB) as conn:
        rows = conn.execute("SELECT cache_key, data FROM cache").fetchall()
    for key_json, data_json in rows:
        key = json.loads(key_json)
        if key.get("endpoint") == _ENDPOINT_MATCHES:
            matches.extend(json.loads(data_json).get("result", []))
    return matches


# ---------------------------------------------------------------------------
# Team tools
# ---------------------------------------------------------------------------

def get_team_info(team_name: str) -> str:
    """
    Get structured general information about an esports team.

    Returns details such as:
    - Region
    - Location
    - Status (active/disbanded)
    - Creation & Disband Dates
    - Total Earning
    - Earning By Year

    Use this when the user asks about a team's background or earnings.
    Args:
        team_name: Team name as it appears on Liquipedia (e.g. "Sentinels").
    """
    try:
        
        page = team_name.replace(" ", "_")
        data = _get(_ENDPOINT_TEAMS, {
            "wiki": _WIKI,
            "conditions": f"[[pagename::{page}]] AND [[namespace::0]]",
            "query": "name, locations, region, status, createdate, disbanddate, earnings, earningsbyyear",
            "limit": 1,
        })
        results = data.get("result", [])
        if not results:
            return f"No team information found for '{team_name}'."

        r = results[0]
        locations = r.get("locations", {})
        locations_str = ", ".join(str(v) for v in locations.values()) if isinstance(locations, dict) and locations else "N/A"

        earningsbyyear = r.get("earningsbyyear", {})
        earnings_str = ", ".join(f"{yr}: {amt}" for yr, amt in sorted(earningsbyyear.items())) \
                       if isinstance(earningsbyyear, dict) else str(earningsbyyear)

        disbanddate = r.get("disbanddate", "N/A")
        if disbanddate == "0000-01-01":
            disbanddate = "N/A"

        return (
            f"Team: {r.get('name', team_name)}\n"
            f"Region: {r.get('region', 'N/A')}\n"
            f"Location(s): {locations_str}\n"
            f"Status: {r.get('status', 'N/A')}\n"
            f"Created: {r.get('createdate', 'N/A')}\n"
            f"Disbanded: {disbanddate}\n"
            f"Total Earnings: {r.get('earnings', 'N/A')}\n"
            f"Earnings by Year: {earnings_str}"
        )
    except Exception as e:
        return f"Error fetching team info: {e}"


def get_team_roster(team_name: str) -> str:
    """
    Get the current player roster for a given esports team.

    Returns a list of players including:
    - Username (in-game name)
    - Real Name
    - Role (e.g. "Captain", which indicates In Game Leader, "Stand-in", which indicates Substitute), if applicable
    - Join Date

    Only includes active players (excludes former players and staff)

    Use this when the user asks about a team's current roster, who plays for a team, team lineups or players
    Args:
        team_name: Team name as it appears on Liquipedia (e.g. "Sentinels").
    """
    try:
        
        page = team_name.replace(" ", "_")
        data = _get(_ENDPOINT_SQUAD, {
            "wiki": _WIKI,
            "conditions": f"[[pagename::{page}]] AND [[namespace::0]] AND [[status::active]] AND [[type::player]]",
            "query": "id, name, role, joindate",
            "limit": 10,
        })
        results = data.get("result", [])
        if not results:
            return f"No active roster found for '{team_name}'."

        lines = [f"Current Active Roster for {team_name}:"]
        for p in results:
            ign = p.get("link") or p.get("id") or "N/A"
            name = p.get("name", "N/A")
            role = p.get("role")
            joindate = p.get("joindate", "N/A")
            if joindate == "0000-01-01":
                joindate = "N/A"
            role_str = f", {role}" if role else ""
            lines.append(f"- {ign}: {name}{role_str}, joined {joindate}")

        return "\n".join(lines)
    except Exception as e:
        return f"Error fetching team roster: {e}"


# ---------------------------------------------------------------------------
# Player info tool (notebook-style, by pagename)
# ---------------------------------------------------------------------------

def get_player_info(player_name: str) -> str:
    """
    Get structured general information about a specific esports player.

    Returns details such as:
    - Real Name
    - Nationality
    - Region they play for
    - Birthday
    - Status
    - Role, if available
    - Career earnings

    Use this when the user asks about a specific player's background, profile, career status, role, or earnings.
    Args:
        player_name: Player's Liquipedia page name / IGN (e.g. "TenZ").
    """
    if not player_name or not player_name.strip():
        return "Error: player_name is required."
    try:
        
        data = _get(_ENDPOINT_PLAYERS, {
            "wiki": _WIKI,
            "conditions": f"([[pagename::{player_name}]] OR [[id::{player_name}]]) AND [[namespace::0]]",
            "query": "name, nationality, region, birthdate, status, earnings, earningsbyyear, extradata",
            "limit": 1,
        })
        results = data.get("result", [])
        if not results:
            return f"No player information found for '{player_name}'."

        r = results[0]
        earningsbyyear = r.get("earningsbyyear", {})
        earnings_str = ", ".join(f"{yr}: {amt}" for yr, amt in sorted(earningsbyyear.items())) \
                       if isinstance(earningsbyyear, dict) else str(earningsbyyear)

        birthdate = r.get("birthdate", "N/A")
        if birthdate == "0000-01-01":
            birthdate = "N/A"

        extradata = r.get("extradata") or {}
        role = extradata.get("role")
        role_line = f"Role: {role}\n" if role else ""

        return (
            f"Player: {player_name}\n"
            f"Real Name: {r.get('name', 'N/A')}\n"
            f"Nationality: {r.get('nationality', 'N/A')}\n"
            f"Region: {r.get('region', 'N/A')}\n"
            f"Birthdate: {birthdate}\n"
            f"Status: {r.get('status', 'N/A')}\n"
            f"{role_line}"
            f"Total Earnings: {r.get('earnings', 'N/A')}\n"
            f"Earnings by Year: {earnings_str}"
        )
    except Exception as e:
        return f"Error fetching player info: {e}"


# ---------------------------------------------------------------------------
# Match / stats tools (cache-backed)
# ---------------------------------------------------------------------------

def get_tournament_matches(tournament_name: str, limit: int = 50) -> str:
    """
    Fetch and cache all match data for a Valorant tournament.

    This populates the local cache used by get_team_stats and get_player_stats.
    Call this first before requesting stats for teams or players in a tournament.

    Args:
        tournament_name: Full tournament name as on Liquipedia
                         (e.g. "VALORANT Masters Santiago 2026").
        limit: Max number of matches to fetch (default 50).
    """
    try:
        data = _get(_ENDPOINT_MATCHES, {
            "wiki": _WIKI,
            "conditions": f"[[tournament::{tournament_name}]] AND [[namespace::0]] ",
            "query": "tournament, match2id, date, bestof, finished, winner, match2opponents, section, extradata",
            "limit": limit,
        })
        count = len(data.get("result", []))
        return f"Fetched and cached {count} matches for '{tournament_name}'."
    except Exception as e:
        return f"Error fetching tournament matches: {e}"


def get_team_stats(team_name: str) -> str:
    """
    Get a team's performance statistics based on cached match data.

    Returns:
    - Matches Played
    - Wins
    - Losses
    - Win Rate
    - Scorelines
    - Map Veto Summary

    Use this to evaluate a team's performance or compare teams when making predictions.

    Args:
        team_name: Team name exactly as it appears in match data (e.g. "Paper Rex").
    """
    try:
        all_matches = _get_cached_matches()
        if not all_matches:
            return "No cached match data found. Call get_tournament_matches first."

        team_name_lower = team_name.lower()
        team_matches = [
            m for m in all_matches
            if any(o.get("name", "").lower() == team_name_lower
                   for o in m.get("match2opponents", []))
        ]
        if not team_matches:
            return f"No cached matches found for '{team_name}'."

        team_matches.sort(
            key=lambda m: datetime.strptime(m.get("date", "1970-01-01 00:00:00"), "%Y-%m-%d %H:%M:%S"),
            reverse=True,
        )

        matches_played = wins = losses = 0
        scorelines = []
        veto_counts: dict = {}

        for match in team_matches:
            opponents = match.get("match2opponents", [])
            if len(opponents) < 2:
                continue

            matches_played += 1
            team = opponent_team = None
            team_index = None

            for idx, opp in enumerate(opponents):
                if opp.get("name", "").lower() == team_name_lower:
                    team, team_index = opp, idx
                else:
                    opponent_team = opp

            team_score = team.get("score", 0)
            opp_score = opponent_team.get("score", 0)
            opp_name = opponent_team.get("name", "Unknown")

            players = team.get("match2players", [])
            rounds_played = 0
            if players:
                rounds_played = players[0].get("extradata", {}).get("overallStats", {}).get("roundsPlayed", 0)

            winner = match.get("winner")
            did_win = winner and int(winner) - 1 == team_index
            if did_win:
                wins += 1
                result = "Win"
            else:
                losses += 1
                result = "Loss"

            scorelines.append(
                f"- {match.get('date', 'N/A')} vs {opp_name}: "
                f"{result} ({team_score}-{opp_score}, {rounds_played} rounds)"
            )

            for veto in ((match.get("extradata") or {}).get("mapveto") or {}).values():
                veto_type = veto.get("type")
                if veto_type in ("ban", "pick"):
                    maps = [veto.get("team1"), veto.get("team2")]
                    action = veto_type
                elif veto_type == "decider":
                    maps = [veto.get("decider")]
                    action = "decider"
                else:
                    continue
                for map_name in maps:
                    if not map_name or map_name == "-":
                        continue
                    veto_counts.setdefault(map_name, {"pick": 0, "ban": 0, "decider": 0})
                    veto_counts[map_name][action] += 1

        win_rate = (wins / matches_played) * 100 if matches_played else 0
        veto_summary = "\n".join(
            f"- {m}: {c['pick']} picks, {c['ban']} bans, {c['decider']} deciders"
            for m, c in sorted(veto_counts.items())
        ) or "No veto data found."

        return (
            f"Team Stats: {team_name}\n"
            f"Matches Played: {matches_played}\n"
            f"Wins: {wins} | Losses: {losses}\n"
            f"Win Rate: {win_rate:.1f}%\n\n"
            f"Scorelines:\n{chr(10).join(scorelines)}\n\n"
            f"Map Veto Summary:\n{veto_summary}"
        )
    except Exception as e:
        return f"Error getting team stats: {e}"


def get_player_stats(player_name: str) -> str:
    """
    Get a player's performance statistics based on cached match data.

    Returns:
    - Current Team
    - Average Kills per Map
    - Average Kills per Round
    - Average Assists per Map
    - Average Deaths per Map
    - Average Damage per Round (ADR)
    - Kill, Assist, Survive or Trade (KAST %)
    - Agent Pick Rate by Map

    Use this to evaluate a player's performance or compare players when making predictions.
    Args:
        player_name: Player's display name exactly as in match data (e.g. "Derke").
    """
    try:
        all_matches = _get_cached_matches()
        if not all_matches:
            return "No cached match data found. Call get_tournament_matches first."

        all_matches.sort(
            key=lambda m: datetime.strptime(m.get("date", "1970-01-01 00:00:00"), "%Y-%m-%d %H:%M:%S"),
            reverse=True,
        )

        player_name_lower = player_name.lower()
        matches_played = maps_played = total_rounds = 0
        total_kills = total_deaths = total_assists = 0
        total_adr = total_kast = 0.0
        agent_counts: dict = {}
        recent_team = None

        for match in all_matches:
            for opponent in match.get("match2opponents", []):
                for player in opponent.get("match2players", []):
                    display = (player.get("displayname") or player.get("name") or "")
                    if display.lower() != player_name_lower:
                        continue

                    if recent_team is None:
                        recent_team = opponent.get("name")

                    stats = player.get("extradata", {}).get("overallStats", {})
                    if not stats:
                        continue

                    matches_played += 1
                    agents = stats.get("agent", {})
                    maps_played += len(agents)
                    total_rounds  += stats.get("roundsPlayed", 0)
                    total_kills   += stats.get("kills", 0)
                    total_deaths  += stats.get("deaths", 0)
                    total_assists += stats.get("assists", 0)
                    total_adr     += stats.get("adr", 0)
                    total_kast    += stats.get("kast", 0)

                    for agent in agents.values():
                        agent_counts[agent] = agent_counts.get(agent, 0) + 1

        if matches_played == 0:
            return f"No cached stats found for '{player_name}'."

        agent_lines = [
            f"- {a}: {c} maps ({c / sum(agent_counts.values()) * 100:.1f}%)"
            for a, c in sorted(agent_counts.items(), key=lambda x: x[1], reverse=True)
        ]

        return (
            f"Player Stats: {player_name}\n"
            f"Team: {recent_team or 'Unknown'}\n"
            f"Matches Played: {matches_played} | Maps Played: {maps_played}\n"
            f"Rounds Played: {total_rounds}\n\n"
            f"Avg Kills/Map: {total_kills / maps_played:.1f}\n"
            f"Avg Deaths/Map: {total_deaths / maps_played:.1f}\n"
            f"Avg Assists/Map: {total_assists / maps_played:.1f}\n"
            f"Avg Kills/Round: {total_kills / total_rounds:.2f}\n"
            f"Avg ADR: {total_adr / matches_played:.1f}\n"
            f"Avg KAST: {total_kast / matches_played:.1f}%\n\n"
            f"Agent Pick Rate:\n{chr(10).join(agent_lines) or 'No agent data.'}"
        )
    except Exception as e:
        return f"Error getting player stats: {e}"
