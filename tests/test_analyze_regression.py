"""
Regression guards for analyze.py's judgment logic, run against the committed
engine-JSON fixture (opera_eval.json) so they need no Stockfish. The
messy.pgn guard does need Stockfish (no committed fixture for it) and is
skipped when it isn't installed.
"""

from engine import analyse_game, find_stockfish
import pytest


def _stockfish_available() -> bool:
    try:
        find_stockfish()
        return True
    except FileNotFoundError:
        return False


def test_opera_qb8_is_brilliant(opera_enriched):
    """16.Qb8+ — the Opera Game queen sacrifice — must classify as brilliant."""
    matches = [mv for mv in opera_enriched["moves"] if mv["san"] == "Qb8+"]
    assert len(matches) == 1
    qb8 = matches[0]
    assert qb8["classification"] == "brilliant"
    assert qb8["side"] == "white"
    assert qb8["fullmove"] == 16
    assert qb8["flags"]["sacrifice"] is True


def test_opera_schema_keys_present(opera_enriched):
    assert opera_enriched["schema_version"] == 1
    for key in ("meta", "engine", "moves", "summary"):
        assert key in opera_enriched

    summary = opera_enriched["summary"]
    for key in ("accuracy", "counts", "phase_avg_winperc_loss", "critical_moments"):
        assert key in summary

    for mv in opera_enriched["moves"]:
        for key in ("phase", "accuracy", "classification", "flags"):
            assert key in mv
        for key in ("sacrifice", "only_move", "missed_win"):
            assert key in mv["flags"]


@pytest.mark.skipif(not _stockfish_available(), reason="Stockfish not installed")
def test_messy_no_brilliants_and_reaches_endgame(fixture_dir):
    """False-positive guard: a messy tactical slugfest with no real sacrifice
    must not be flagged brilliant, and must be long/simplified enough to
    reach the endgame phase."""
    from analyze import analyze

    engine_json = analyse_game(
        pgn_path=str(fixture_dir / "messy.pgn"), depth=12, threads=1,
    )
    enriched = analyze(engine_json)

    classifications = {mv["classification"] for mv in enriched["moves"]}
    assert "brilliant" not in classifications

    phases = {mv["phase"] for mv in enriched["moves"]}
    assert "endgame" in phases
