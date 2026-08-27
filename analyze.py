"""
analyze.py — judgment layer for chess-coach.

Consumes the engine-JSON produced by engine.py and enriches it with the
"human" reading of the game. It makes ZERO engine calls — every number it
needs (evals, best/second-best moves, win% loss, FENs) is already in the
engine JSON. This is where all the finicky judgment lives, so the thresholds
and heuristics are named constants at the top, documented, and tunable.

What it adds
------------
Per move:
    classification : one of the CLASS_* labels below (chess.com-style)
    phase          : "opening" | "middlegame" | "endgame"
    accuracy       : 0-100, this move's accuracy (Lichess model)
    flags          : {sacrifice, only_move, missed_win} booleans

Game level (under "summary"):
    accuracy       : {"white": x, "black": y}
    counts         : per-side tally of each classification
    phase_loss     : per-side average win% lost in each phase
                     (this is the "where do you actually lose games" signal)
    critical_moments : the 2-3 biggest swings, with context

The label taxonomy and their meaning
------------------------------------
Judged primarily on WIN% LOSS, not raw centipawns, because a 100cp slip at
equality is disastrous while the same slip at +9 is nothing. Win% loss is
position-aware; raw cpl is kept only for display.

    blunder    : win% loss >= BLUNDER          (threw away a lot)
    mistake    : win% loss >= MISTAKE
    inaccuracy : win% loss >= INACCURACY
    -- everything below here kept (near-)best value; we then refine: --
    brilliant  : a SOUND SACRIFICE that is still (near) best  [see _is_brilliant]
    great      : the ONLY good move at a real decision point   [see _is_great]
    book       : early, sensible move in opening territory
    best       : engine's top choice
    excellent  : not top choice but negligible loss
    good       : fine, minor loss

A separate `missed_win` flag marks the specific, painful case of having a
clearly winning move available and not playing it (folded into the narrative
rather than given its own label, to keep the core taxonomy clean).

Usage
-----
    python analyze.py opera_eval.json                 # enriched JSON -> stdout
    python analyze.py opera_eval.json -o opera.json

    from analyze import analyze
    enriched = analyze(engine_json_dict)
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from typing import Any, Dict, List, Optional

import chess

# --------------------------------------------------------------------------- #
# Tunable thresholds — the "hard calls", named and in one place.              #
# --------------------------------------------------------------------------- #

# Win%-loss cutoffs for the error tiers (points of win expectancy, 0-100).
BLUNDER = 20.0
MISTAKE = 10.0
INACCURACY = 5.0

# "Best-ish": win% loss at or below this counts as having played the top move
# in spirit even if not the exact engine first choice.
NEAR_BEST = 2.0

# Brilliant (sound sacrifice) parameters.
SAC_MATERIAL = 2.0      # must give up at least this many points of material
SAC_MIN_WINPERC = 45.0  # ...and still be at least roughly equal afterwards
SAC_MAX_LOSS = 3.0      # ...and the move must itself be (near) best

# Great (only-move) parameters.
ONLY_MOVE_GAP = 12.0    # best must beat 2nd-best by this much win% ...
ONLY_MOVE_LO = 12.0     # ...at a live decision point (not already decided):
ONLY_MOVE_HI = 88.0     #    win% before roughly within [LO, HI].

# Missed-win: a clearly winning move was available and not taken.
MISSED_WIN_AVAIL = 80.0     # best move gave >= this win% ...
MISSED_WIN_DROP = MISTAKE   # ...and the player lost at least a mistake's worth.

# Book: plies at/under this, with no real error, are treated as theory.
BOOK_PLIES = 8

# Phase detection (non-pawn, non-king material summed over BOTH sides;
# Q=9 R=5 B=3 N=3; a full board = 62).
PHASE_ENDGAME_MATERIAL = 24     # <= this -> endgame
PHASE_OPENING_MAX_FULLMOVE = 12  # opening only within the first N full moves ...
PHASE_OPENING_MIN_MATERIAL = 56  # ...and before ~3 minor pieces' worth is gone.

# How many critical moments to surface.
N_CRITICAL_MOMENTS = 3

CLASS_LABELS = [
    "brilliant", "great", "best", "excellent", "good",
    "book", "inaccuracy", "mistake", "blunder",
]

_PIECE_VALUES = {
    chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3,
    chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 0,
}


# --------------------------------------------------------------------------- #
# Win% helpers (kept identical to engine.py's model so numbers line up).      #
# --------------------------------------------------------------------------- #

def win_percent(cp: float) -> float:
    return 50.0 + 50.0 * (2.0 / (1.0 + math.exp(-0.00368208 * cp)) - 1.0)


def move_accuracy(winperc_loss: float) -> float:
    """Lichess per-move accuracy model, from win% lost on this move."""
    acc = 103.1668 * math.exp(-0.04354 * winperc_loss) - 3.1669
    return max(0.0, min(100.0, acc))


# --------------------------------------------------------------------------- #
# Material helpers                                                            #
# --------------------------------------------------------------------------- #

def _material_balance(fen: str, mover_is_white: bool) -> float:
    """Material (mover minus opponent), in points, for the given FEN."""
    board = chess.Board(fen)
    white = sum(_PIECE_VALUES[p.piece_type] for p in board.piece_map().values()
                if p.color == chess.WHITE)
    black = sum(_PIECE_VALUES[p.piece_type] for p in board.piece_map().values()
                if p.color == chess.BLACK)
    return (white - black) if mover_is_white else (black - white)


def _non_pawn_material_total(fen: str) -> float:
    """Sum of non-pawn, non-king material for BOTH sides (phase signal)."""
    board = chess.Board(fen)
    total = 0.0
    for p in board.piece_map().values():
        if p.piece_type not in (chess.PAWN, chess.KING):
            total += _PIECE_VALUES[p.piece_type]
    return total


# --------------------------------------------------------------------------- #
# Phase detection                                                             #
# --------------------------------------------------------------------------- #

def _phase_for(fen_after: str, fullmove: int) -> str:
    """
    Classify the phase of the position *after* a move.

    Endgame is decided by remaining material (naturally sticky, since material
    only decreases). Opening is the early, still-developed stretch. Everything
    else is middlegame.
    """
    material = _non_pawn_material_total(fen_after)
    if material <= PHASE_ENDGAME_MATERIAL:
        return "endgame"
    if fullmove <= PHASE_OPENING_MAX_FULLMOVE and material >= PHASE_OPENING_MIN_MATERIAL:
        return "opening"
    return "middlegame"


# --------------------------------------------------------------------------- #
# Special-move detectors (the finicky part)                                   #
# --------------------------------------------------------------------------- #

def _is_brilliant(move: Dict[str, Any], next_move: Optional[Dict[str, Any]]) -> bool:
    """
    Brilliant (!!): a SOUND SACRIFICE.

    The player gives up material that STAYS given up once the forcing sequence
    settles, yet remains at least fine, having played a (near) best move:

        material at the quiet end of the engine's best line from the
        resulting position  <=  material before the move  -  SAC_MATERIAL
        AND win% after the move  >= SAC_MIN_WINPERC   (still at least ok)
        AND win% loss of the move <= SAC_MAX_LOSS     (the move is ~best)

    The crucial detail is "stays given up". A move that captures and is simply
    recaptured (or a quiet move whose piece is recaptured after a check) shows
    a momentary material dip that returns to even; that is NOT a sacrifice.
    We therefore replay the engine's principal variation from the post-move
    position (`best_line_after`, provided by engine.py) to a quiet point and
    measure material THERE, not one ply in. No engine call is made here.

    Canonical cases this gets right:
      * queen-sac-into-mate (Opera Game 16.Qb8+): line ends in mate a queen
        down -> flagged.
      * sound exchange sac: player stays down the exchange with compensation
        -> flagged.
      * ordinary recapture / in-between check then recapture: material returns
        to even by the quiet point -> NOT flagged.
    """
    if move["winperc_loss"] > SAC_MAX_LOSS:
        return False
    if move["winperc_after"] < SAC_MIN_WINPERC:
        return False

    mover_is_white = move["side"] == "white"
    before = _material_balance(move["fen_before"], mover_is_white)

    # Replay the engine's best line from the resulting position until it goes
    # quiet, tracking the mover's material balance.
    board = chess.Board(move["fen_after"])
    settled = _material_balance(board.fen(), mover_is_white)
    for uci in move.get("best_line_after", []):
        try:
            mv = chess.Move.from_uci(uci)
        except ValueError:
            break
        if mv not in board.legal_moves:
            break
        board.push(mv)
        settled = _material_balance(board.fen(), mover_is_white)

    # A true sacrifice: still materially down at the quiet point.
    return settled <= before - SAC_MATERIAL


def _is_great(move: Dict[str, Any]) -> bool:
    """
    Great (!): the ONLY good move at a genuine decision point.

    The player found (near) the best move, that move is meaningfully better
    than the second-best (a real "only move"), and the position was still
    live — not already winning or lost, where finding the one move matters
    less. Uses the best/second-best gap already in the engine JSON.
    """
    if move["winperc_loss"] > NEAR_BEST:
        return False
    best = move.get("best_move")
    second = move.get("second_best")
    if not best or not second:
        return False
    gap = win_percent(best["cp_mover"]) - win_percent(second["cp_mover"])
    if gap < ONLY_MOVE_GAP:
        return False
    return ONLY_MOVE_LO <= move["winperc_before"] <= ONLY_MOVE_HI


def _missed_win(move: Dict[str, Any]) -> bool:
    """Had a clearly winning move available, and let it slip by >= a mistake."""
    best = move.get("best_move")
    if not best:
        return False
    best_winperc = win_percent(best["cp_mover"])
    return best_winperc >= MISSED_WIN_AVAIL and move["winperc_loss"] >= MISSED_WIN_DROP


# --------------------------------------------------------------------------- #
# Classification                                                              #
# --------------------------------------------------------------------------- #

def _classify(move: Dict[str, Any], next_move: Optional[Dict[str, Any]]) -> str:
    """Return the single label for a move. Error tiers take precedence."""
    loss = move["winperc_loss"]
    if loss >= BLUNDER:
        return "blunder"
    if loss >= MISTAKE:
        return "mistake"
    if loss >= INACCURACY:
        return "inaccuracy"

    # From here the move kept (near-)best value; refine the "good" bucket.
    if _is_brilliant(move, next_move):
        return "brilliant"
    if _is_great(move):
        return "great"
    if move["ply"] <= BOOK_PLIES:
        return "book"
    if move["is_best"]:
        return "best"
    if loss <= 1.0:
        return "excellent"
    return "good"


# --------------------------------------------------------------------------- #
# Public entry point                                                          #
# --------------------------------------------------------------------------- #

def analyze(engine_json: Dict[str, Any]) -> Dict[str, Any]:
    """Enrich engine-JSON in place-ish (returns a new dict) with judgments."""
    data = json.loads(json.dumps(engine_json))  # defensive deep copy
    moves = data["moves"]

    # Per-move enrichment.
    for i, mv in enumerate(moves):
        nxt = moves[i + 1] if i + 1 < len(moves) else None
        mv["phase"] = _phase_for(mv["fen_after"], mv["fullmove"])
        mv["accuracy"] = round(move_accuracy(mv["winperc_loss"]), 1)
        mv["classification"] = _classify(mv, nxt)
        mv["flags"] = {
            "sacrifice": mv["classification"] == "brilliant",
            "only_move": mv["classification"] == "great",
            "missed_win": _missed_win(mv),
        }

    data["summary"] = _summarize(moves)
    return data


def _summarize(moves: List[Dict[str, Any]]) -> Dict[str, Any]:
    sides = ("white", "black")
    counts = {s: {label: 0 for label in CLASS_LABELS} for s in sides}
    acc_samples = {s: [] for s in sides}
    phase_loss = {s: {"opening": [], "middlegame": [], "endgame": []} for s in sides}

    for mv in moves:
        s = mv["side"]
        counts[s][mv["classification"]] += 1
        acc_samples[s].append(mv["accuracy"])
        phase_loss[s][mv["phase"]].append(mv["winperc_loss"])

    def _mean(xs: List[float]) -> Optional[float]:
        return round(sum(xs) / len(xs), 1) if xs else None

    accuracy = {s: _mean(acc_samples[s]) for s in sides}
    phase_avg_loss = {
        s: {ph: _mean(vals) for ph, vals in phase_loss[s].items()} for s in sides
    }

    return {
        "accuracy": accuracy,
        "counts": counts,
        "phase_avg_winperc_loss": phase_avg_loss,
        "critical_moments": _critical_moments(moves),
    }


def _critical_moments(moves: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    The N biggest swings caused by a side's own move, ranked by win% lost.
    These are the turning points a coach would rewind to.
    """
    ranked = sorted(moves, key=lambda m: m["winperc_loss"], reverse=True)
    out: List[Dict[str, Any]] = []
    for mv in ranked:
        if mv["winperc_loss"] < INACCURACY:
            break
        best = mv.get("best_move")
        out.append({
            "ply": mv["ply"],
            "fullmove": mv["fullmove"],
            "side": mv["side"],
            "san": mv["san"],
            "classification": mv["classification"],
            "phase": mv["phase"],
            "winperc_before": mv["winperc_before"],
            "winperc_after": mv["winperc_after"],
            "winperc_loss": mv["winperc_loss"],
            "best_move_san": best["san"] if best else None,
            "missed_win": mv["flags"]["missed_win"],
        })
        if len(out) >= N_CRITICAL_MOMENTS:
            break
    return out


# --------------------------------------------------------------------------- #
# CLI                                                                         #
# --------------------------------------------------------------------------- #

def _main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Judgment layer over engine JSON.")
    ap.add_argument("engine_json", help="path to engine.py output JSON")
    ap.add_argument("-o", "--out", help="write enriched JSON here (default stdout)")
    args = ap.parse_args(argv)

    with open(args.engine_json, "r", encoding="utf-8") as fh:
        engine_json = json.load(fh)

    enriched = analyze(engine_json)
    text = json.dumps(enriched, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text)
        print(f"Wrote {args.out}.", file=sys.stderr)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
