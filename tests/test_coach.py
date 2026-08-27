import pytest

from coach import build_brief, coach


def test_build_brief_is_markdown_digest(opera_enriched):
    brief = build_brief(opera_enriched)
    assert "Coaching brief" in brief
    assert "Accuracy" in brief
    assert "Critical moments" in brief


def test_build_brief_filters_by_user_color(opera_enriched):
    brief_white = build_brief(opera_enriched, user_color="white")
    assert "black:" not in brief_white.split("## Accuracy")[1].split("##")[0]


def test_coach_off_returns_none(opera_enriched):
    assert coach(opera_enriched, mode="off") is None


def test_coach_auto_without_key_writes_brief_and_returns_none(opera_enriched, tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    result = coach(opera_enriched, mode="auto", out_dir=str(tmp_path))
    assert result is None
    briefs = list(tmp_path.glob("*.coach-brief.md"))
    assert len(briefs) == 1
    assert "Coaching brief" in briefs[0].read_text()


def test_coach_api_mode_without_key_raises(opera_enriched, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(RuntimeError):
        coach(opera_enriched, mode="api")
