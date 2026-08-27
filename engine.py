"""
engine.py — Stockfish evaluation layer for chess-coach.

Responsibility (and ONLY this):
    Take a game (PGN file, PGN string, or a python-chess Game) and produce a
    structured JSON dict of per-move engine evaluations. It does NOT classify
    moves, detect phases, or write reports — that is analyze.py's job. This
    separation is deliberate: engine.py is the slow, deterministic part; every
    downstream layer consumes its JSON and adds no further engine calls.

Design notes
------------
* Each *position* along the game is evaluated exactly once (N+1 evals for an
  N-ply game), with multipv=2. This is the efficient standard method:

      Let E(P) = engine score of position P, from the point of view of the
      side to move in P.

      For ply i (mover = side to move in P_i, resulting in P_{i+1}):
          eval_before (mover POV) =  E(P_i)
          eval_after  (mover POV) = -E(P_{i+1})   # side to move flipped
          centipawn loss          =  E(P_i) - (-E(P_{i+1}))

  So we walk the positions once, reuse each position's eval as the "after"
  of the previous ply, and never evaluate the same position twice.

* multipv=2 gives us, for free, the best AND second-best move at every
  position. analyze.py needs the gap between them for "great move"
  (only-move) detection, and needs the next ply's best move for
  sacrifice/brilliant detection. Everything analyze.py needs is therefore
  already in this JSON — it makes zero engine calls.

* Scores are stored three ways per move so downstream code never has to
  re-derive them:
      - mover-POV cp (for centipawn loss / win% loss / accuracy)
      - White-POV cp of the resulting position (for the eval-bar timeline)
      - raw {"type": "cp"|"mate", "value": N} objects (human-readable / audit)

Usage
-----
    python engine.py game.pgn                       # -> analysis to stdout
    python engine.py game.pgn -o out.json --depth 18
    python engine.py --pgn-string "1. e4 e5 ..." --depth 16

    # or as a library:
    from engine import analyse_game, find_stockfish
    data = analyse_game(pgn_path="game.pgn", depth=18)
"""

from __future__ import annotations

import argparse
import io
import json
import math
import os
import shutil
import sys
from typing import Any, Dict, List, Optional

import chess
import chess.engine
import chess.pgn

# --------------------------------------------------------------------------- #
# Configuration defaults (all overridable via CLI / function args)            #
# --------------------------------------------------------------------------- #

DEFAULT_DEPTH = 18          # Stockfish search depth per position
DEFAULT_MULTIPV = 2         # need >=2 for only-move ("great") detection
DEFAULT_THREADS = 1         # keep deterministic + portable by default
DEFAULT_HASH_MB = 128
MATE_SCORE = 10000          # internal cp value a forced mate maps to
PV_STORE_PLIES = 8          # plies of principal variation kept per position
                            # (enough to let a capture sequence go quiet)

# Common locations a cloner's Stockfish might live in, checked after PATH.
_COMMON_STOCKFISH_PATHS = [
    "/usr/games/stockfish",       # Debian/Ubuntu apt package
    "/usr/local/bin/stockfish",
    "/opt/homebrew/bin/stockfish",  # Apple Silicon Homebrew
    "/usr/bin/stockfish",
]


# --------------------------------------------------------------------------- #
# Locating the Stockfish binary                                               #
# --------------------------------------------------------------------------- #

def find_stockfish(config_path: Optional[str] = None) -> str:
    """
    Resolve the Stockfish binary, in priority order:
        1. explicit `config_path` argument
        2. STOCKFISH_PATH environment variable
        3. `stockfish` on the system PATH
        4. a short list of common install locations

    Raises FileNotFoundError with an actionable message if none work.
    """
    candidates: List[Optional[str]] = [
        config_path,
        os.environ.get("STOCKFISH_PATH"),
        shutil.which("stockfish"),
    ]
    for c in candidates:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    for p in _COMMON_STOCKFISH_PATHS:
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    raise FileNotFoundError(
        "Stockfish not found. Install it and/or set STOCKFISH_PATH.\n"
        "  macOS:         brew install stockfish\n"
        "  Debian/Ubuntu: sudo apt install stockfish\n"
        "  Windows:       download from https://stockfishchess.org/download/\n"
        "Then either put it on your PATH or set STOCKFISH_PATH=/path/to/stockfish"
    )


# --------------------------------------------------------------------------- #
# Score helpers                                                               #
# --------------------------------------------------------------------------- #

def _cp_from_score(score: chess.engine.Score) -> int:
    """A relative Score -> signed centipawns, mates mapped to +/- MATE_SCORE."""
    return score.score(mate_score=MATE_SCORE)


def win_percent(cp: float) -> float:
    """
    Convert centipawns (from one side's POV) to that side's win expectancy 0-100.
    Lichess model; saturates gracefully for mate-sized cp values.
    """
    return 50.0 + 50.0 * (2.0 / (1.0 + math.exp(-0.00368208 * cp)) - 1.0)


def _raw_score_obj(score: chess.engine.Score) -> Dict[str, Any]:
    """Human-readable/audit form of a relative score."""
    if score.is_mate():
        return {"type": "mate", "value": score.mate()}
    return {"type": "cp", "value": score.score()}


# --------------------------------------------------------------------------- #
# Core: evaluate every position once                                          #
# --------------------------------------------------------------------------- #

def _evaluate_positions(
    board_start: chess.Board,
    moves: List[chess.Move],
    engine: chess.engine.SimpleEngine,
    depth: int,
    multipv: int,
) -> List[Dict[str, Any]]:
    """
    Walk the game move-by-move, evaluating each position (before every move,
    plus the final position) exactly once with multipv analysis.

    Returns one record per *position* (len == len(moves) + 1). Each record:
        {
          "fen": <fen>,
          "turn": "white"|"black",       # side to move in this position
          "pv": [ {san, uci, cp_relative, score_obj}, ... up to multipv ],
        }
    cp_relative is from the POV of the side to move in this position.
    The final position has pv == [] if it is terminal (mate/stalemate).
    """
    board = board_start.copy()
    limit = chess.engine.Limit(depth=depth)
    position_records: List[Dict[str, Any]] = []

    # Full move list including the terminal position after the last move.
    for i in range(len(moves) + 1):
        turn = "white" if board.turn == chess.WHITE else "black"
        pv_entries: List[Dict[str, Any]] = []

        if board.is_game_over(claim_draw=False):
            position_records.append({"fen": board.fen(), "turn": turn, "pv": []})
        else:
            infos = engine.analyse(board, limit, multipv=multipv)
            if isinstance(infos, dict):  # multipv=1 returns a single dict
                infos = [infos]
            for info in infos:
                pv_moves = info.get("pv") or []
                if not pv_moves:
                    continue
                mv = pv_moves[0]
                rel = info["score"].relative  # POV of side to move
                pv_entries.append(
                    {
                        "san": board.san(mv),
                        "uci": mv.uci(),
                        "cp_relative": _cp_from_score(rel),
                        "score_obj": _raw_score_obj(rel),
                        # First few plies of the engine's line, for downstream
                        # exchange-sequence resolution (sacrifice detection).
                        "pv_uci": [m.uci() for m in pv_moves[:PV_STORE_PLIES]],
                    }
                )
            position_records.append(
                {"fen": board.fen(), "turn": turn, "pv": pv_entries}
            )

        # Advance to the next position (unless we just recorded the terminal one)
        if i < len(moves):
            board.push(moves[i])

    return position_records


def _assemble_moves(
    board_start: chess.Board,
    moves: List[chess.Move],
    positions: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """
    Turn the per-position evaluations into per-move records, computing
    centipawn loss and win% loss from the mover's point of view.
    """
    out: List[Dict[str, Any]] = []
    board = board_start.copy()

    for i, mv in enumerate(moves):
        pos_before = positions[i]        # side to move == mover
        pos_after = positions[i + 1]     # side to move == opponent
        mover = pos_before["turn"]
        mover_is_white = mover == "white"

        san = board.san(mv)
        fen_before = board.fen()
        board.push(mv)
        fen_after = board.fen()

        # eval_before (mover POV) = best line's score at pos_before
        best = pos_before["pv"][0] if pos_before["pv"] else None
        second = pos_before["pv"][1] if len(pos_before["pv"]) > 1 else None
        cp_before = best["cp_relative"] if best else 0

        # eval_after (mover POV) = -(score of pos_after, which is opponent POV)
        if pos_after["pv"]:
            cp_after_opp = pos_after["pv"][0]["cp_relative"]
            cp_after = -cp_after_opp
            after_obj = pos_after["pv"][0]["score_obj"]
        else:
            # terminal position after the move: derive from board state
            tmp = chess.Board(fen_after)
            if tmp.is_checkmate():
                # side to move (opponent) is mated -> mover POV is +mate
                cp_after = MATE_SCORE
                after_obj = {"type": "mate", "value": 0}
            else:  # stalemate / other draw
                cp_after = 0
                after_obj = {"type": "cp", "value": 0}

        # Clamp for a sane centipawn-loss display (don't punish already-won
        # positions with absurd losses); win% handles saturation itself.
        c_before = max(-1000, min(1000, cp_before))
        c_after = max(-1000, min(1000, cp_after))
        cpl = max(0, c_before - c_after)

        wp_before = win_percent(cp_before)
        wp_after = win_percent(cp_after)
        wp_loss = max(0.0, wp_before - wp_after)

        # White-POV eval of the resulting position, for the eval-bar timeline.
        eval_white_cp = cp_after if mover_is_white else -cp_after

        # Engine's best continuation FROM the resulting position (fen_after).
        # analyze.py replays this to let exchange sequences settle before
        # judging whether material was truly sacrificed.
        best_line_after = (
            pos_after["pv"][0]["pv_uci"] if pos_after["pv"] else []
        )

        record: Dict[str, Any] = {
            "ply": i + 1,
            "fullmove": board_start.fullmove_number + (i // 2),
            "side": mover,
            "san": san,
            "uci": mv.uci(),
            "fen_before": fen_before,
            "fen_after": fen_after,
            "eval_before": {"cp_mover": cp_before,
                            "score_obj": (best["score_obj"] if best
                                          else {"type": "cp", "value": 0})},
            "eval_after": {"cp_mover": cp_after, "score_obj": after_obj},
            "eval_white_cp": eval_white_cp,
            "best_move": ({"san": best["san"], "uci": best["uci"],
                           "cp_mover": best["cp_relative"]} if best else None),
            "second_best": ({"san": second["san"], "uci": second["uci"],
                             "cp_mover": second["cp_relative"]} if second else None),
            "best_line_after": best_line_after,
            "cpl": cpl,
            "winperc_before": round(wp_before, 2),
            "winperc_after": round(wp_after, 2),
            "winperc_loss": round(wp_loss, 2),
            "is_best": bool(best and best["uci"] == mv.uci()),
        }
        out.append(record)

    return out


# --------------------------------------------------------------------------- #
# Public entry point                                                          #
# --------------------------------------------------------------------------- #

def analyse_game(
    pgn_path: Optional[str] = None,
    pgn_string: Optional[str] = None,
    game: Optional[chess.pgn.Game] = None,
    depth: int = DEFAULT_DEPTH,
    multipv: int = DEFAULT_MULTIPV,
    threads: int = DEFAULT_THREADS,
    hash_mb: int = DEFAULT_HASH_MB,
    engine_path: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Analyse a single game and return the engine-JSON dict (the contract that
    analyze.py and report.py consume). Supply exactly one of pgn_path,
    pgn_string, or game.
    """
    game = _load_game(pgn_path=pgn_path, pgn_string=pgn_string, game=game)
    board_start = game.board()  # respects SetUp/FEN headers if present
    moves = list(game.mainline_moves())

    sf_path = engine_path or find_stockfish()
    engine = chess.engine.SimpleEngine.popen_uci(sf_path)
    try:
        engine.configure({"Threads": threads, "Hash": hash_mb})
        positions = _evaluate_positions(board_start, moves, engine, depth, multipv)
    finally:
        engine.quit()

    move_records = _assemble_moves(board_start, moves, positions)

    headers = dict(game.headers)
    return {
        "schema_version": 1,
        "meta": {
            "white": headers.get("White", "?"),
            "black": headers.get("Black", "?"),
            "result": headers.get("Result", "*"),
            "eco": headers.get("ECO", ""),
            "opening": headers.get("Opening", ""),
            "time_control": headers.get("TimeControl", ""),
            "date": headers.get("Date", ""),
            "event": headers.get("Event", ""),
            "site": headers.get("Site", ""),
            "headers": headers,
        },
        "engine": {
            "name": _engine_name(sf_path),
            "depth": depth,
            "multipv": multipv,
        },
        "moves": move_records,
    }


# --------------------------------------------------------------------------- #
# Small utilities                                                             #
# --------------------------------------------------------------------------- #

def _load_game(
    pgn_path: Optional[str],
    pgn_string: Optional[str],
    game: Optional[chess.pgn.Game],
) -> chess.pgn.Game:
    provided = [x for x in (pgn_path, pgn_string, game) if x is not None]
    if len(provided) != 1:
        raise ValueError("Supply exactly one of pgn_path, pgn_string, or game.")
    if game is not None:
        return game
    if pgn_path is not None:
        with open(pgn_path, "r", encoding="utf-8") as fh:
            g = chess.pgn.read_game(fh)
    else:
        g = chess.pgn.read_game(io.StringIO(pgn_string))
    if g is None:
        raise ValueError("Could not parse a game from the provided PGN.")
    return g


def _engine_name(sf_path: str) -> str:
    try:
        eng = chess.engine.SimpleEngine.popen_uci(sf_path)
        name = eng.id.get("name", "Stockfish")
        eng.quit()
        return name
    except Exception:
        return "Stockfish"


# --------------------------------------------------------------------------- #
# CLI                                                                         #
# --------------------------------------------------------------------------- #

def _main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Stockfish evaluation layer.")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("pgn", nargs="?", help="path to a .pgn file")
    src.add_argument("--pgn-string", help="a PGN passed inline as a string")
    ap.add_argument("-o", "--out", help="write JSON here (default: stdout)")
    ap.add_argument("--depth", type=int, default=DEFAULT_DEPTH)
    ap.add_argument("--multipv", type=int, default=DEFAULT_MULTIPV)
    ap.add_argument("--threads", type=int, default=DEFAULT_THREADS)
    ap.add_argument("--hash", type=int, default=DEFAULT_HASH_MB, dest="hash_mb")
    ap.add_argument("--engine-path", help="explicit path to Stockfish binary")
    args = ap.parse_args(argv)

    data = analyse_game(
        pgn_path=args.pgn,
        pgn_string=args.pgn_string,
        depth=args.depth,
        multipv=args.multipv,
        threads=args.threads,
        hash_mb=args.hash_mb,
        engine_path=args.engine_path,
    )
    text = json.dumps(data, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text)
        print(f"Wrote {args.out} ({len(data['moves'])} moves).", file=sys.stderr)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
