import copy

from report import build_aggregate_report, build_single_game_report


def _assert_offline(html_out: str) -> None:
    assert "cdn." not in html_out.lower()
    assert "<script src=" not in html_out


def test_single_game_report_smoke(opera_enriched):
    html_out = build_single_game_report(opera_enriched)
    assert html_out.lower().startswith("<!doctype html>")
    assert "<svg" in html_out
    assert "brilliant" in html_out.lower() or "!!" in html_out
    _assert_offline(html_out)


def test_single_game_report_with_coach_text(opera_enriched):
    html_out = build_single_game_report(opera_enriched, coach_text="Great game!")
    assert "Great game!" in html_out


def test_aggregate_report_smoke(opera_enriched):
    games = []
    for i in range(3):
        g = copy.deepcopy(opera_enriched)
        g["_user_color"] = "white" if i % 2 == 0 else "black"
        g["_user_result"] = "win"
        g["_end_time"] = 1700000000 + i * 1000
        g["_eco"] = "C41"
        g["_opening"] = "Philidor Defense"
        games.append(g)

    html_out = build_aggregate_report(games, "testuser")
    assert html_out.lower().startswith("<!doctype html>")
    assert "testuser" in html_out
    _assert_offline(html_out)
