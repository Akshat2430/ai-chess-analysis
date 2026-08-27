"""
coach.py — optional LLM narrative layer for chess-coach.

Turns the enriched analysis into a short coaching write-up organized around
opening / middlegame / endgame / tactics and the critical moments. Never
required: every caller must handle a None return, and this module works with
zero dependencies installed — the `anthropic` package is imported lazily,
only on the code path that actually needs it.

Backend selection (coach(), in order):
    1. mode == "off"                                -> None
    2. ANTHROPIC_API_KEY set, mode in {auto, api}    -> call the Anthropic
       Messages API, return the narrative text.
    3. otherwise, mode in {auto, claude_code}        -> "brief mode": write a
       markdown coaching brief + ready-to-use prompt to
       <out_dir>/<game>.coach-brief.md and return None. This is the zero-key
       path — the user (or Claude Code's own model) reads the brief and
       writes the coaching in-editor.

`user_color` (optional) narrows "your mistakes" to one side — cli.py passes
it through from fetch.Game.user_color when the game came from a known
Chess.com username; for a pasted PGN with no known user it's None and both
sides are covered.
"""

from __future__ import annotations

import os
import re
import sys
from typing import Any, Dict, List, Optional

# Sonnet-tier default per current Anthropic docs (docs.claude.com) — see
# the model table there for current ids; override via --model / ANTHROPIC_MODEL.
DEFAULT_MODEL = "claude-sonnet-5"
MAX_MISTAKES_LISTED = 8


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return slug or "game"


def _brief_filename(enriched: Dict[str, Any]) -> str:
    meta = enriched["meta"]
    white = _slugify(meta.get("white", "white"))
    black = _slugify(meta.get("black", "black"))
    date = _slugify(meta.get("date", "") or "")
    stem = f"{white}-vs-{black}" + (f"-{date}" if date else "")
    return f"{stem}.coach-brief.md"


def _mistakes_for(enriched: Dict[str, Any], user_color: Optional[str]) -> List[Dict[str, Any]]:
    sides = [user_color] if user_color else ["white", "black"]
    out = [
        mv for mv in enriched["moves"]
        if mv["side"] in sides and mv["classification"] in ("mistake", "blunder")
    ]
    return out[:MAX_MISTAKES_LISTED]


def build_brief(enriched: Dict[str, Any], user_color: Optional[str] = None) -> str:
    """A markdown coaching digest — no LLM call. This is also exactly what
    gets fed to the Anthropic API when a key is available (kept short: the
    digest, not the full move-by-move JSON)."""
    meta = enriched["meta"]
    summary = enriched["summary"]
    sides = [user_color] if user_color else ["white", "black"]

    lines = [
        f"# Coaching brief — {meta.get('white','?')} vs {meta.get('black','?')}",
        f"Result: {meta.get('result','*')} · {meta.get('opening','') or 'Unknown opening'}"
        f" ({meta.get('eco','') or '?'}) · {meta.get('date','') or '?'}",
        "",
        "## Accuracy",
    ]
    for s in sides:
        lines.append(f"- {s}: {summary['accuracy'][s]}")

    lines += ["", "## Where win% is lost, by phase"]
    for s in sides:
        loss = summary["phase_avg_winperc_loss"][s]
        parts = ", ".join(f"{p}: {v}" for p, v in loss.items())
        lines.append(f"- {s}: {parts}")

    lines += ["", "## Critical moments"]
    if summary["critical_moments"]:
        for cm in summary["critical_moments"]:
            lines.append(
                f"- Move {cm['fullmove']} ({cm['side']}): {cm['san']} was a "
                f"{cm['classification']} — best was {cm.get('best_move_san') or '?'}. "
                f"Win% {cm['winperc_before']} → {cm['winperc_after']}"
                + (" (missed a win)" if cm.get("missed_win") else "")
            )
    else:
        lines.append("- None above the inaccuracy threshold.")

    mistakes = _mistakes_for(enriched, user_color)
    lines += ["", "## Mistakes and blunders" + (f" ({user_color})" if user_color else "")]
    if mistakes:
        for mv in mistakes:
            lines.append(
                f"- Move {mv['fullmove']} ({mv['side']}): {mv['san']} "
                f"[{mv['classification']}], win% loss {mv['winperc_loss']}, "
                f"phase {mv['phase']}"
            )
    else:
        lines.append("- None — clean game.")

    return "\n".join(lines) + "\n"


_COACH_PROMPT_INSTRUCTIONS = """
You are a friendly, specific chess coach. Using the coaching brief above,
write a short (under 400 words), beginner-friendly write-up organized around:
opening, middlegame, endgame, tactics/calculation, and the critical moments.
Be concrete and tie every point to an actual move from the brief — no generic
chess advice. End with one or two things to practice next.
""".strip()


def _write_brief_file(enriched: Dict[str, Any], user_color: Optional[str], out_dir: str) -> str:
    brief = build_brief(enriched, user_color)
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, _brief_filename(enriched))
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(brief)
        fh.write("\n---\n\n")
        fh.write(_COACH_PROMPT_INSTRUCTIONS)
        fh.write("\n")
    return path


def coach(
    enriched: Dict[str, Any],
    *,
    mode: str = "auto",
    model: Optional[str] = None,
    user_color: Optional[str] = None,
    out_dir: str = "reports",
) -> Optional[str]:
    if mode == "off":
        return None
    if mode not in ("auto", "api", "claude_code"):
        raise ValueError(f"Unknown coach mode: {mode!r}")

    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if api_key and mode in ("auto", "api"):
        try:
            return _coach_via_api(enriched, model=model, user_color=user_color, api_key=api_key)
        except ImportError:
            if mode == "api":
                raise RuntimeError(
                    "coach mode='api' needs the 'anthropic' package: pip install anthropic"
                ) from None
            print("anthropic package not installed — falling back to a coaching brief. "
                  "Run: pip install anthropic", file=sys.stderr)

    if mode == "api":
        raise RuntimeError("coach mode='api' requires ANTHROPIC_API_KEY to be set.")

    path = _write_brief_file(enriched, user_color, out_dir)
    print(f"Coaching brief written to {path} (no ANTHROPIC_API_KEY set).")
    return None


def _coach_via_api(
    enriched: Dict[str, Any],
    *,
    model: Optional[str],
    user_color: Optional[str],
    api_key: str,
) -> Optional[str]:
    import anthropic  # lazy import — optional dependency, only needed here

    brief = build_brief(enriched, user_color)
    model_id = model or os.environ.get("ANTHROPIC_MODEL") or DEFAULT_MODEL

    client = anthropic.Anthropic(api_key=api_key)
    response = client.messages.create(
        model=model_id,
        max_tokens=1024,
        system="You are a friendly, specific chess coach for a beginner-to-intermediate player.",
        messages=[{
            "role": "user",
            "content": brief + "\n\n" + _COACH_PROMPT_INSTRUCTIONS,
        }],
    )
    return "".join(block.text for block in response.content if block.type == "text")
