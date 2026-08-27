"""
cli.py — chess-coach entry point.

Glues fetch.py / engine.py / analyze.py / coach.py / report.py together, with
per-game caching (engine analysis is slow) and progress output.

Usage
-----
    python cli.py game --user <name> [--last N | --index K]
    python cli.py game --pgn path/to/game.pgn
    python cli.py game --pgn-string "1. e4 e5 ..."
    python cli.py aggregate --user <name> --last 20

    # common options:
      --depth 18 --threads 1 --multipv 2
      --coach {auto,api,claude_code,off}  --model <id>
      --time-class {bullet,blitz,rapid,daily}
      --out reports/  --open/--no-open   --no-cache --refresh --engine-path <path>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import webbrowser
from typing import Any, Dict, Optional

from analyze import analyze
from engine import analyse_game
from fetch import ChessComError, Game, fetch_games, load_pgn
from coach import coach as run_coach
from report import build_single_game_report, build_aggregate_report

# Load ANTHROPIC_API_KEY / ANTHROPIC_MODEL from a .env file in the working
# directory, if present. Optional dependency — the tool runs fine without
# python-dotenv installed; users can still `export` the vars themselves.
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

CACHE_DIR = ".cache"
REPORTS_DIR = "reports"


# --------------------------------------------------------------------------- #
# Caching                                                                     #
# --------------------------------------------------------------------------- #

def _cache_key_for(game: Game) -> str:
    basis = game.url if game.url else game.pgn
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]


def _cache_path(cache_dir: str, key: str) -> str:
    return os.path.join(cache_dir, f"{key}.json")


def _load_cache(cache_dir: str, key: str) -> Optional[Dict[str, Any]]:
    path = _cache_path(cache_dir, key)
    if not os.path.isfile(path):
        return None
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _write_cache(cache_dir: str, key: str, enriched: Dict[str, Any]) -> None:
    os.makedirs(cache_dir, exist_ok=True)
    with open(_cache_path(cache_dir, key), "w", encoding="utf-8") as fh:
        json.dump(enriched, fh)


def analyse_or_cached(
    game: Game,
    *,
    args: argparse.Namespace,
    progress_prefix: str = "",
) -> Dict[str, Any]:
    """Return an enriched analysis for `game`, using the cache unless disabled."""
    key = _cache_key_for(game)
    use_cache = not args.no_cache and not args.refresh

    if use_cache:
        cached = _load_cache(CACHE_DIR, key)
        if cached is not None:
            if progress_prefix:
                print(f"{progress_prefix}(cached)", file=sys.stderr)
            return cached

    if progress_prefix:
        print(f"{progress_prefix}analysing with Stockfish (depth {args.depth})...",
              file=sys.stderr)

    engine_json = analyse_game(
        pgn_string=game.pgn,
        depth=args.depth,
        threads=args.threads,
        multipv=args.multipv,
        engine_path=args.engine_path,
    )
    enriched = analyze(engine_json)

    if not args.no_cache:
        _write_cache(CACHE_DIR, key, enriched)

    return enriched


# --------------------------------------------------------------------------- #
# Output helpers                                                              #
# --------------------------------------------------------------------------- #

def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return slug or "game"


def _report_filename(meta: Dict[str, Any]) -> str:
    white = _slugify(meta.get("white", "white"))
    black = _slugify(meta.get("black", "black"))
    date = _slugify(meta.get("date", "") or "")
    stem = f"{white}-vs-{black}" + (f"-{date}" if date else "")
    return f"{stem}.html"


def _write_report(out_dir: str, filename: str, html_out: str, open_browser: bool) -> str:
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, filename)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(html_out)
    print(f"Wrote {path}")
    if open_browser:
        webbrowser.open(f"file://{os.path.abspath(path)}")
    return path


# --------------------------------------------------------------------------- #
# `game` subcommand                                                           #
# --------------------------------------------------------------------------- #

def _resolve_single_game(args: argparse.Namespace) -> Game:
    if args.pgn:
        return load_pgn(args.pgn)
    if args.pgn_string:
        return load_pgn(args.pgn_string)

    # --user path: --last N (Nth most recent, 1-based) or --index K (0-based)
    if args.last is not None:
        n = args.last
        games = fetch_games(args.user, max_games=n, time_class=args.time_class)
        if len(games) < n:
            raise ChessComError(
                f"{args.user} only has {len(games)} matching game(s); "
                f"can't select --last {n}."
            )
        return games[n - 1]

    index = args.index or 0
    games = fetch_games(args.user, max_games=index + 1, time_class=args.time_class)
    if len(games) <= index:
        raise ChessComError(
            f"{args.user} only has {len(games)} matching game(s); "
            f"can't select --index {index}."
        )
    return games[index]


def analyse_single(args: argparse.Namespace) -> str:
    """Resolve -> analyse -> coach -> render -> write, returning the report path.
    Raises on failure; the CLI wrapper (`cmd_game`) turns those into exit codes,
    the web UI (`webui`) turns them into an error page."""
    game = _resolve_single_game(args)
    enriched = analyse_or_cached(game, args=args, progress_prefix="Analysing game: ")
    coach_text = run_coach(
        enriched, mode=args.coach, model=args.model,
        user_color=game.user_color, out_dir=args.out,
    )
    html_out = build_single_game_report(enriched, coach_text=coach_text)
    filename = _report_filename(enriched["meta"])
    return _write_report(args.out, filename, html_out, open_browser=args.open)


def cmd_game(args: argparse.Namespace) -> int:
    try:
        analyse_single(args)
    except (ChessComError, ValueError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except FileNotFoundError as e:
        print(str(e), file=sys.stderr)
        return 1
    return 0


# --------------------------------------------------------------------------- #
# `aggregate` subcommand                                                      #
# --------------------------------------------------------------------------- #

def _with_user_context(enriched: Dict[str, Any], game: Game) -> Dict[str, Any]:
    """Attach the user-relative fields report.py's aggregate view needs, without
    persisting them into the (user-agnostic) analysis cache."""
    out = dict(enriched)
    out["_user_color"] = game.user_color
    out["_user_result"] = game.user_result
    out["_end_time"] = game.end_time
    out["_eco"] = game.eco or enriched["meta"].get("eco", "")
    out["_opening"] = game.opening or enriched["meta"].get("opening", "")
    return out


def analyse_aggregate(args: argparse.Namespace) -> str:
    """Analyse `args.last` recent games and write the dashboard, returning its
    path. Raises on failure (see `analyse_single` for the rationale)."""
    games = fetch_games(args.user, max_games=args.last, time_class=args.time_class)
    if not games:
        raise ChessComError(
            f"No games found for {args.user!r} matching the given filters."
        )

    enriched_games = []
    total = len(games)
    for i, game in enumerate(games, start=1):
        prefix = f"Analysing game {i}/{total}: {game.white} vs {game.black} — "
        enriched = analyse_or_cached(game, args=args, progress_prefix=prefix)
        enriched_games.append(_with_user_context(enriched, game))

    html_out = build_aggregate_report(enriched_games, args.user)
    filename = f"{_slugify(args.user)}-aggregate.html"
    return _write_report(args.out, filename, html_out, open_browser=args.open)


def cmd_aggregate(args: argparse.Namespace) -> int:
    try:
        analyse_aggregate(args)
    except ChessComError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except FileNotFoundError as e:
        print(str(e), file=sys.stderr)
        return 1
    return 0


# --------------------------------------------------------------------------- #
# Argument parsing                                                            #
# --------------------------------------------------------------------------- #

def _add_common_options(sp: argparse.ArgumentParser) -> None:
    sp.add_argument("--depth", type=int, default=18)
    sp.add_argument("--threads", type=int, default=1)
    sp.add_argument("--multipv", type=int, default=2)
    sp.add_argument("--coach", choices=["auto", "api", "claude_code", "off"], default="auto")
    sp.add_argument("--model", default=None)
    sp.add_argument("--time-class", dest="time_class",
                     choices=["bullet", "blitz", "rapid", "daily"], default=None)
    sp.add_argument("--out", default=REPORTS_DIR)
    sp.add_argument("--open", dest="open", action="store_true", default=True)
    sp.add_argument("--no-open", dest="open", action="store_false")
    sp.add_argument("--no-cache", action="store_true")
    sp.add_argument("--refresh", action="store_true")
    sp.add_argument("--engine-path", dest="engine_path", default=None)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="chess-coach", description="Local chess analysis tool.")
    sub = ap.add_subparsers(dest="command", required=True)

    game_sp = sub.add_parser("game", help="Analyse a single game and produce an HTML report.")
    src = game_sp.add_mutually_exclusive_group(required=True)
    src.add_argument("--user", help="Chess.com username")
    src.add_argument("--pgn", help="path to a .pgn file")
    src.add_argument("--pgn-string", dest="pgn_string", help="a PGN passed inline as a string")
    sel = game_sp.add_mutually_exclusive_group()
    sel.add_argument("--last", type=int, default=None,
                      help="the Nth most recent game (1 = most recent)")
    sel.add_argument("--index", type=int, default=None,
                      help="0-based index into the newest-first game list")
    _add_common_options(game_sp)
    game_sp.set_defaults(func=cmd_game)

    agg_sp = sub.add_parser("aggregate", help="Analyse recent games and build a dashboard.")
    agg_sp.add_argument("--user", required=True, help="Chess.com username")
    agg_sp.add_argument("--last", type=int, default=20, help="number of recent games to analyse")
    _add_common_options(agg_sp)
    agg_sp.set_defaults(func=cmd_aggregate)

    serve_sp = sub.add_parser(
        "serve", help="Start a local web UI (a form — no terminal flags needed).")
    serve_sp.add_argument("--host", default="127.0.0.1", help="bind address (default: 127.0.0.1)")
    serve_sp.add_argument("--port", type=int, default=8000, help="port (default: 8000)")
    serve_sp.add_argument("--out", default=REPORTS_DIR, help="where to write reports")
    serve_sp.add_argument("--open", dest="open", action="store_true", default=True)
    serve_sp.add_argument("--no-open", dest="open", action="store_false")
    serve_sp.set_defaults(func=cmd_serve)

    return ap


def cmd_serve(args: argparse.Namespace) -> int:
    from webui import serve
    serve(
        analyse_single=analyse_single,
        analyse_aggregate=analyse_aggregate,
        host=args.host,
        port=args.port,
        out_dir=args.out,
        open_browser=args.open,
    )
    return 0


def main(argv: Optional[list] = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    if args.command == "game" and args.user and args.last is None and args.index is None:
        args.last = 1
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
