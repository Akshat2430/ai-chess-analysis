"""
fetch.py — game input layer for chess-coach.

Two data sources normalized into one `Game` record:
    - Chess.com public API, by username (fetch_games)
    - Raw PGN, pasted text or a file path (load_pgn)

Produces PGN text and lightweight metadata only; engine.py and analyze.py are
never imported or called here.

Usage (as a library)
---------------------
    from fetch import fetch_games, load_pgn, annotate_user

    games = fetch_games("hikaru", max_games=20, time_class="blitz")
    game = load_pgn("game.pgn")
"""

from __future__ import annotations

import io
import os
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import chess.pgn
import requests

CHESS_COM_BASE = "https://api.chess.com/pub"

# Chess.com 403s any request without a descriptive User-Agent.
USER_AGENT = "chess-coach (local analysis tool)"

_SESSION = requests.Session()
_SESSION.headers.update({"User-Agent": USER_AGENT})


class ChessComError(Exception):
    """Raised for unrecoverable Chess.com API failures (bad user, no data, ...)."""


# --------------------------------------------------------------------------- #
# Normalized game record                                                      #
# --------------------------------------------------------------------------- #

@dataclass
class Game:
    pgn: str
    url: Optional[str] = None
    end_time: Optional[int] = None
    time_class: Optional[str] = None
    white: str = "?"
    black: str = "?"
    result: str = "*"                    # raw PGN result: "1-0"/"0-1"/"1/2-1/2"
    # user-relative fields, filled in by annotate_user()
    user_color: Optional[str] = None     # "white" | "black" | None
    user_result: Optional[str] = None    # "win" | "loss" | "draw" | None
    eco: str = ""
    opening: str = ""


def annotate_user(game: Game, username: str) -> Game:
    """Fill in user-relative fields by matching `username` to white/black (case-insensitive)."""
    uname = username.lower()
    if game.white.lower() == uname:
        color: Optional[str] = "white"
    elif game.black.lower() == uname:
        color = "black"
    else:
        color = None

    game.user_color = color
    game.user_result = _user_result(game.result, color) if color else None
    return game


def _user_result(pgn_result: str, color: str) -> Optional[str]:
    if pgn_result == "1/2-1/2":
        return "draw"
    if pgn_result == "1-0":
        return "win" if color == "white" else "loss"
    if pgn_result == "0-1":
        return "win" if color == "black" else "loss"
    return None


# --------------------------------------------------------------------------- #
# Chess.com public API                                                        #
# --------------------------------------------------------------------------- #

def fetch_archive_urls(username: str) -> List[str]:
    """GET /player/{username}/games/archives -> list of monthly archive URLs, oldest first."""
    resp = _get(f"{CHESS_COM_BASE}/player/{username}/games/archives")
    return resp.json().get("archives", [])


def fetch_month(archive_url: str) -> List[Dict[str, Any]]:
    """GET a monthly archive URL -> list of raw Chess.com game dicts."""
    resp = _get(archive_url)
    return resp.json().get("games", [])


def fetch_games(
    username: str,
    *,
    max_games: Optional[int] = None,
    time_class: Optional[str] = None,
    rules: str = "chess",
) -> List[Game]:
    """
    Fetch `username`'s games, newest first, walking archives from the most
    recent month backward and stopping once `max_games` are collected.
    Filters to `rules` (default: standard chess, skipping chess960/variants)
    and optionally `time_class` (bullet|blitz|rapid|daily).
    """
    archive_urls = fetch_archive_urls(username)
    if not archive_urls:
        raise ChessComError(
            f"No games found for Chess.com user {username!r} (account has no archives)."
        )

    out: List[Game] = []
    for archive_url in reversed(archive_urls):
        raw_games = fetch_month(archive_url)
        for raw in reversed(raw_games):
            if raw.get("rules") != rules:
                continue
            if time_class is not None and raw.get("time_class") != time_class:
                continue
            game = _normalize_raw_game(raw)
            annotate_user(game, username)
            out.append(game)
            if max_games is not None and len(out) >= max_games:
                return out
    return out


def _normalize_raw_game(raw: Dict[str, Any]) -> Game:
    pgn_text = raw.get("pgn", "")
    headers = _pgn_headers(pgn_text)
    white_info = raw.get("white") or {}
    black_info = raw.get("black") or {}
    return Game(
        pgn=pgn_text,
        url=raw.get("url"),
        end_time=raw.get("end_time"),
        time_class=raw.get("time_class"),
        white=white_info.get("username", headers.get("White", "?")),
        black=black_info.get("username", headers.get("Black", "?")),
        result=headers.get("Result", "*"),
        eco=headers.get("ECO", ""),
        opening=headers.get("Opening", ""),
    )


def _pgn_headers(pgn_text: str) -> Dict[str, str]:
    if not pgn_text:
        return {}
    game = chess.pgn.read_game(io.StringIO(pgn_text))
    return dict(game.headers) if game else {}


def _get(url: str, *, _retried: bool = False) -> requests.Response:
    resp = _SESSION.get(url, timeout=15)
    if resp.status_code == 404:
        raise ChessComError(f"Chess.com returned 404 for {url} (no such user or archive).")
    if resp.status_code == 429:
        if _retried:
            raise ChessComError(f"Chess.com rate-limited us (429) even after backing off: {url}")
        wait = float(resp.headers.get("Retry-After", 2))
        time.sleep(wait)
        return _get(url, _retried=True)
    resp.raise_for_status()
    return resp


# --------------------------------------------------------------------------- #
# Raw PGN input                                                               #
# --------------------------------------------------------------------------- #

def load_pgn(path_or_string: str) -> Game:
    """Load a Game from either a path to a .pgn file or a raw PGN string."""
    if os.path.isfile(path_or_string):
        with open(path_or_string, "r", encoding="utf-8") as fh:
            pgn_text = fh.read()
    else:
        pgn_text = path_or_string

    game = chess.pgn.read_game(io.StringIO(pgn_text))
    if game is None:
        raise ValueError("Could not parse a game from the given PGN.")

    headers = dict(game.headers)
    return Game(
        pgn=pgn_text,
        white=headers.get("White", "?"),
        black=headers.get("Black", "?"),
        result=headers.get("Result", "*"),
        eco=headers.get("ECO", ""),
        opening=headers.get("Opening", ""),
    )
