import pytest

from report import _render_markdown
from webui import _args_from_form, _render_form


def test_markdown_renders_headings_lists_and_inline():
    md = (
        "## Opening\n\n"
        "You played the **Philidor** and `3...Bg4` was premature.\n\n"
        "- passive *knight* retreat\n"
        "- no castling\n\n"
        "1. castle earlier\n"
        "2. count defenders\n"
    )
    out = _render_markdown(md)
    assert "<h3>Opening</h3>" in out
    assert "<strong>Philidor</strong>" in out
    assert "<code>3...Bg4</code>" in out
    assert "<em>knight</em>" in out
    assert out.count("<ul>") == 1 and out.count("<ol>") == 1
    assert "<li>castle earlier</li>" in out


def test_markdown_escapes_html():
    out = _render_markdown("watch out for <script>alert(1)</script> here")
    assert "<script>" not in out
    assert "&lt;script&gt;" in out


def test_args_from_form_single_game():
    mode, ns = _args_from_form(
        {"username": "hikaru", "mode": "game", "count": "3",
         "speed": "fast", "coach": "on", "time_class": "blitz"},
        out_dir="reports",
    )
    assert mode == "game"
    assert ns.user == "hikaru" and ns.last == 3
    assert (ns.depth, ns.threads) == (12, 2)
    assert ns.coach == "auto" and ns.time_class == "blitz"


def test_args_from_form_aggregate_defaults_count():
    mode, ns = _args_from_form(
        {"username": "hikaru", "mode": "aggregate", "count": ""}, out_dir="reports"
    )
    assert mode == "aggregate" and ns.last == 20


def test_args_from_form_pgn_forces_single_game():
    mode, ns = _args_from_form(
        {"pgn": "1. e4 e5 2. Nf3", "mode": "aggregate"}, out_dir="reports"
    )
    assert mode == "game"
    assert ns.pgn_string == "1. e4 e5 2. Nf3" and ns.user is None


def test_args_from_form_requires_input():
    with pytest.raises(ValueError):
        _args_from_form({"mode": "game"}, out_dir="reports")


def test_render_form_is_self_contained():
    page = _render_form("reports")
    assert page.lower().startswith("<!doctype html>")
    assert "cdn." not in page.lower()
    assert "<script src=" not in page
