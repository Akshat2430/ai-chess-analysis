"""
report.py — enriched JSON -> self-contained HTML for chess-coach.

Two builders, both returning a complete HTML string with no external CSS/JS/
CDN dependencies (every board is a pre-rendered inline SVG from python-chess;
a few lines of vanilla JS handle stepping/interaction). Consumes the enriched
dict produced by analyze.analyze() — makes zero engine calls.
"""

from __future__ import annotations

import html
import json
import re
from typing import Any, Dict, List, Optional

import chess
import chess.svg

# --------------------------------------------------------------------------- #
# Shared styling                                                              #
# --------------------------------------------------------------------------- #

PALETTE = {
    "brilliant": "#1baca6",
    "great": "#5c8bb0",
    "best": "#81b64c",
    "excellent": "#95bb5d",
    "good": "#a3a3a3",
    "book": "#a88865",
    "inaccuracy": "#f7c631",
    "mistake": "#e58f2a",
    "blunder": "#ca3431",
}

SYMBOLS = {
    "brilliant": "!!",
    "great": "!",
    "inaccuracy": "?!",
    "mistake": "?",
    "blunder": "??",
}

BASE_CSS = """
:root {
  --bg: #f7f8fa; --panel: #ffffff; --panel-2: #f1f3f6; --text: #14161b;
  --muted: #667085; --border: #e5e7eb; --accent: #3b6ea5; --accent-soft: #e9f1f9;
  --radius: 14px;
  --shadow: 0 1px 2px rgba(16,24,40,.05), 0 8px 24px rgba(16,24,40,.05);
}
@media (prefers-color-scheme: dark) {
  :root { --bg: #0e1013; --panel: #16191e; --panel-2: #1d2127; --text: #e7e9ec;
          --muted: #949aa4; --border: #292e36; --accent: #6ea8e0; --accent-soft: #182633;
          --shadow: 0 1px 2px rgba(0,0,0,.3), 0 8px 28px rgba(0,0,0,.4); }
}
* { box-sizing: border-box; }
body {
  margin: 0; padding: 32px 20px 48px; background: var(--bg); color: var(--text);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
  line-height: 1.5; -webkit-font-smoothing: antialiased;
}
.wrap { max-width: 1080px; margin: 0 auto; }
h1 { margin: 0; font-size: 1.5rem; font-weight: 650; letter-spacing: -0.01em; }
h2 { margin: 0 0 14px; font-size: 1.1rem; font-weight: 640; letter-spacing: -0.01em; }
h3 { margin: 0 0 6px; font-size: 1rem; font-weight: 620; }
.panel { background: var(--panel); border: 1px solid var(--border);
         border-radius: var(--radius); padding: 22px; margin-bottom: 18px;
         box-shadow: var(--shadow); }
.muted { color: var(--muted); }
a { color: var(--accent); }
table { border-collapse: collapse; width: 100%; }
td, th { padding: 6px 10px; text-align: left; }
.tag { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px;
       letter-spacing: 0.03em; text-transform: uppercase; color: white; font-weight: 700;
       vertical-align: middle; }
.stats { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 16px; }
.stat { flex: 1 1 110px; background: var(--panel-2); border: 1px solid var(--border);
        border-radius: 10px; padding: 12px 14px; }
.stat .num { font-size: 1.45rem; font-weight: 680; letter-spacing: -0.02em; }
.stat .lbl { font-size: 11px; text-transform: uppercase; letter-spacing: 0.05em;
             color: var(--muted); margin-top: 2px; }
.subtitle { color: var(--muted); margin-top: 6px; font-size: 0.92rem; }
.footer { text-align: center; color: var(--muted); font-size: 12px; margin-top: 8px; }

/* rendered-markdown coaching body */
.md > :first-child { margin-top: 0; }
.md h2, .md h3, .md h4 { margin: 20px 0 8px; font-weight: 640; }
.md h2 { font-size: 1.05rem; } .md h3 { font-size: 1rem; } .md h4 { font-size: 0.95rem; }
.md p { margin: 0 0 12px; }
.md ul, .md ol { margin: 0 0 12px; padding-left: 22px; }
.md li { margin: 3px 0; }
.md strong { font-weight: 680; }
.md code { background: var(--panel-2); border: 1px solid var(--border);
           padding: 1px 5px; border-radius: 5px; font-size: 0.88em;
           font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
.badge { display: inline-block; font-size: 10px; font-weight: 700; letter-spacing: 0.06em;
         text-transform: uppercase; color: var(--accent); border: 1px solid var(--accent);
         border-radius: 999px; padding: 1px 7px; margin-left: 8px; vertical-align: middle; }
"""


# --------------------------------------------------------------------------- #
# Minimal, safe Markdown -> HTML (stdlib only, for the coaching narrative)     #
# --------------------------------------------------------------------------- #

def _md_inline(escaped: str) -> str:
    """Inline formatting on already HTML-escaped text: **bold**, *italic*,
    _italic_, `code`. Safe because the input is escaped first, so no tag can
    be introduced by the source text."""
    escaped = re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)
    escaped = re.sub(r"\*\*([^*]+?)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"(?<![\w*])\*([^*\n]+?)\*(?![\w*])", r"<em>\1</em>", escaped)
    escaped = re.sub(r"(?<!\w)_([^_\n]+?)_(?!\w)", r"<em>\1</em>", escaped)
    return escaped


def _render_markdown(text: str) -> str:
    """Convert a small, common Markdown subset to HTML: ATX headings, unordered
    and ordered lists, and blank-line-separated paragraphs, plus the inline
    rules above. Not a full CommonMark implementation — just enough for the
    coach write-up."""
    lines = text.replace("\r\n", "\n").split("\n")
    out: List[str] = []
    para: List[str] = []
    list_type: Optional[str] = None  # "ul" | "ol" | None

    def flush_para() -> None:
        if para:
            out.append("<p>" + _md_inline(" ".join(para)) + "</p>")
            para.clear()

    def flush_list() -> None:
        nonlocal list_type
        if list_type:
            out.append(f"</{list_type}>")
            list_type = None

    for raw in lines:
        line = raw.rstrip()
        stripped = line.strip()

        if not stripped:
            flush_para()
            flush_list()
            continue

        heading = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if heading:
            flush_para()
            flush_list()
            level = min(len(heading.group(1)) + 1, 4)  # '#' -> h2, keep <=h4
            out.append(f"<h{level}>{_md_inline(html.escape(heading.group(2)))}</h{level}>")
            continue

        ul = re.match(r"^[-*]\s+(.*)$", stripped)
        ol = re.match(r"^\d+[.)]\s+(.*)$", stripped)
        if ul or ol:
            flush_para()
            want = "ul" if ul else "ol"
            if list_type != want:
                flush_list()
                out.append(f"<{want}>")
                list_type = want
            item = (ul or ol).group(1)
            out.append("<li>" + _md_inline(html.escape(item)) + "</li>")
            continue

        flush_list()
        para.append(html.escape(stripped))

    flush_para()
    flush_list()
    return "\n".join(out)


def _fmt_eval(cp: float) -> str:
    if cp >= 9000:
        return "+M"
    if cp <= -9000:
        return "-M"
    pawns = cp / 100.0
    return f"{pawns:+.1f}"


def _class_tag(classification: str) -> str:
    color = PALETTE.get(classification, "#888")
    label = classification.replace("_", " ")
    return f'<span class="tag" style="background:{color}">{html.escape(label)}</span>'


def _render_board_svg(fen: str, lastmove_uci: Optional[str] = None, size: int = 400) -> str:
    board = chess.Board(fen)
    lastmove = None
    if lastmove_uci:
        try:
            lastmove = chess.Move.from_uci(lastmove_uci)
        except ValueError:
            lastmove = None
    check_square = board.king(board.turn) if board.is_check() else None
    return chess.svg.board(board, lastmove=lastmove, check=check_square, size=size)


# --------------------------------------------------------------------------- #
# Single-game report                                                          #
# --------------------------------------------------------------------------- #

def build_single_game_report(enriched: Dict[str, Any], coach_text: Optional[str] = None) -> str:
    meta = enriched["meta"]
    moves = enriched["moves"]
    summary = enriched["summary"]
    engine_info = enriched.get("engine", {})

    # Position 0 = starting position (fen_before of the first move, or the
    # game's own board if there are no moves at all).
    boards: List[str] = []
    eval_cps: List[int] = []
    move_meta: List[Optional[Dict[str, str]]] = [None]  # index 0 = start

    if moves:
        boards.append(_render_board_svg(moves[0]["fen_before"]))
        eval_cps.append(0)
    else:
        boards.append(_render_board_svg(chess.STARTING_FEN))
        eval_cps.append(0)

    for mv in moves:
        boards.append(_render_board_svg(mv["fen_after"], lastmove_uci=mv["uci"]))
        cp = mv["eval_white_cp"]
        eval_cps.append(max(-1000, min(1000, cp)))
        dots = "." if mv["side"] == "white" else "…"
        cls = mv["classification"].replace("_", " ")
        move_meta.append({
            "label": f'{mv["fullmove"]}{dots} {mv["san"]}  ·  {cls}',
            "color": PALETTE.get(mv["classification"], "#888"),
        })

    move_list_html = _build_move_list_html(moves)
    legend_html = _build_legend_html(moves)
    critical_html = _build_critical_moments_html(summary.get("critical_moments", []))
    coach_html = _build_coach_section_html(coach_text)

    acc = summary.get("accuracy", {})
    subtitle_bits = [
        html.escape(meta.get("opening", "") or "Unknown opening"),
        (f"ECO {html.escape(meta['eco'])}" if meta.get("eco") else ""),
        html.escape(meta.get("date", "") or ""),
    ]
    subtitle = " · ".join(b for b in subtitle_bits if b)

    stat_cards = "".join([
        _stat_card(html.escape(meta.get("result", "*")), "Result"),
        _stat_card(_fmt_acc(acc.get("white")), "White accuracy"),
        _stat_card(_fmt_acc(acc.get("black")), "Black accuracy"),
        _stat_card(str(len(moves)), "Half-moves"),
        _stat_card(str(engine_info.get("depth", "?")), "Engine depth"),
    ])

    header_html = f"""
<div class="panel">
  <h1>{html.escape(meta.get('white','?'))} <span class="muted">vs</span> {html.escape(meta.get('black','?'))}</h1>
  <div class="subtitle">{subtitle or '&mdash;'}</div>
  <div class="stats">{stat_cards}</div>
</div>
"""

    data_json = json.dumps({
        "boards": boards,
        "evals": eval_cps,
        "moveMeta": move_meta,
        "moveCount": len(moves),
    })

    return f"""<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(meta.get('white','?'))} vs {html.escape(meta.get('black','?'))} — chess-coach</title>
<style>{BASE_CSS}
.board-row {{ display: flex; gap: 20px; align-items: flex-start; flex-wrap: wrap; }}
.board-wrap {{ flex: 0 0 auto; line-height: 0; border-radius: 10px; overflow: hidden;
              border: 1px solid var(--border); }}
.board-wrap svg {{ display: block; max-width: 100%; height: auto; }}
.eval-col {{ display: flex; flex-direction: column; align-items: center; gap: 6px; }}
.eval-bar-outer {{ position: relative; width: 16px; height: 400px; background: #101114;
                    border-radius: 8px; overflow: hidden;
                    display: flex; flex-direction: column-reverse; }}
.eval-bar-white {{ background: #f0f0f2; width: 100%; flex: 0 0 auto; transition: height .18s ease; }}
.eval-bar-outer::after {{ content: ""; position: absolute; left: 0; right: 0; top: 50%;
                          border-top: 1px dashed rgba(128,128,128,.6); }}
.eval-label {{ font-size: 13px; font-weight: 640; font-variant-numeric: tabular-nums; }}
.board-side {{ flex: 1; min-width: 240px; }}
.controls {{ display: flex; gap: 8px; align-items: center; }}
.controls button {{ padding: 6px 12px; cursor: pointer; border: 1px solid var(--border);
                    background: var(--panel-2); color: var(--text); border-radius: 8px;
                    font-size: 14px; font-weight: 550; }}
.controls button:hover {{ border-color: var(--accent); color: var(--accent); }}
.controls input[type=range] {{ flex: 1; accent-color: var(--accent); }}
.move-info {{ margin-top: 12px; font-weight: 600; font-variant-numeric: tabular-nums;
             min-height: 1.4em; }}
.ply-count {{ margin-top: 2px; font-size: 12px; }}
.moves {{ display: flex; flex-wrap: wrap; gap: 3px 2px; font-variant-numeric: tabular-nums;
          font-size: 14.5px; }}
.mv-group {{ display: inline-flex; align-items: baseline; gap: 4px; margin-right: 8px; }}
.mv-no {{ color: var(--muted); font-size: 0.85em; min-width: 1.6em; text-align: right; }}
.movecell {{ cursor: pointer; border-radius: 6px; padding: 2px 7px; font-weight: 560; }}
.movecell:hover {{ background: var(--accent-soft); }}
.movecell.active {{ background: var(--accent-soft); outline: 2px solid var(--accent); }}
.movecell .sym {{ font-size: 0.82em; margin-left: 1px; }}
.legend {{ display: flex; flex-wrap: wrap; gap: 12px; margin-top: 16px;
           padding-top: 14px; border-top: 1px solid var(--border);
           font-size: 12px; color: var(--muted); }}
.legend span.item {{ display: inline-flex; align-items: center; gap: 5px; }}
.legend .sw {{ width: 10px; height: 10px; border-radius: 3px; display: inline-block; }}
.crit-item {{ cursor: pointer; border: 1px solid var(--border); border-radius: 10px;
              padding: 11px 14px; margin-bottom: 8px; transition: border-color .12s ease; }}
.crit-item:last-child {{ margin-bottom: 0; }}
.crit-item:hover {{ border-color: var(--accent); }}
.crit-item .headline {{ margin-bottom: 3px; }}
.crit-item .detail {{ color: var(--muted); font-size: 13px; }}
.miss {{ color: #ca3431; font-weight: 640; }}
</style>
</head>
<body>
<div class="wrap">
{header_html}
{coach_html}
<div class="panel">
  <h2>Board</h2>
  <div class="board-row">
    <div class="board-wrap" id="board-wrap"></div>
    <div class="eval-col">
      <div class="eval-bar-outer"><div class="eval-bar-white" id="eval-bar" style="height:50%"></div></div>
      <div class="eval-label" id="eval-label">+0.0</div>
    </div>
    <div class="board-side">
      <div class="controls">
        <button id="btn-prev">&larr; Prev</button>
        <input type="range" id="ply-slider" min="0" max="{len(moves)}" value="0">
        <button id="btn-next">Next &rarr;</button>
      </div>
      <div class="move-info" id="move-info">Starting position</div>
      <div class="ply-count muted" id="ply-label">Move 0 of {len(moves)}</div>
    </div>
  </div>
</div>
<div class="panel">
  <h2>Moves</h2>
  <div class="moves">{move_list_html}</div>
  {legend_html}
</div>
<div class="panel">
  <h2>Critical moments</h2>
  {critical_html}
</div>
<div class="footer">Generated by chess-coach &mdash; a local, self-hosted analysis tool</div>
</div>
<script>
const DATA = {data_json};

let ply = 0;
const boardWrap = document.getElementById('board-wrap');
const evalBar = document.getElementById('eval-bar');
const evalLabel = document.getElementById('eval-label');
const plyLabel = document.getElementById('ply-label');
const moveInfo = document.getElementById('move-info');
const slider = document.getElementById('ply-slider');

function fmtEval(cp) {{
  if (cp >= 900) return '+M';
  if (cp <= -900) return '-M';
  const pawns = cp / 100;
  return (pawns >= 0 ? '+' : '') + pawns.toFixed(1);
}}

function showPly(p) {{
  ply = Math.max(0, Math.min(DATA.moveCount, p));
  boardWrap.innerHTML = DATA.boards[ply];
  const cp = DATA.evals[ply];
  const pctWhite = Math.max(0, Math.min(100, 50 + 50 * (cp / 1000)));
  evalBar.style.height = pctWhite + '%';
  evalLabel.textContent = fmtEval(cp);
  slider.value = ply;
  plyLabel.textContent = 'Move ' + ply + ' of ' + DATA.moveCount;
  const meta = DATA.moveMeta[ply];
  moveInfo.textContent = meta ? meta.label : 'Starting position';
  moveInfo.style.color = meta ? meta.color : '';
  document.querySelectorAll('.movecell.active').forEach(el => el.classList.remove('active'));
  const active = document.querySelector('.movecell[data-ply="' + ply + '"]');
  if (active) {{
    active.classList.add('active');
    active.scrollIntoView({{block: 'nearest'}});
  }}
}}

document.getElementById('btn-prev').onclick = () => showPly(ply - 1);
document.getElementById('btn-next').onclick = () => showPly(ply + 1);
slider.oninput = (e) => showPly(parseInt(e.target.value, 10));
document.querySelectorAll('.movecell').forEach(el => {{
  el.onclick = () => showPly(parseInt(el.dataset.ply, 10));
}});
document.querySelectorAll('.crit-item').forEach(el => {{
  el.onclick = () => showPly(parseInt(el.dataset.ply, 10));
}});
document.addEventListener('keydown', (e) => {{
  if (e.key === 'ArrowLeft') showPly(ply - 1);
  if (e.key === 'ArrowRight') showPly(ply + 1);
}});

showPly(0);
</script>
</body></html>
"""


def _fmt_acc(value: Any) -> str:
    if value is None or value == "":
        return "—"
    try:
        return f"{float(value):.1f}"
    except (TypeError, ValueError):
        return html.escape(str(value))


def _stat_card(value: str, label: str) -> str:
    return f'<div class="stat"><div class="num">{value}</div><div class="lbl">{html.escape(label)}</div></div>'


def _build_move_list_html(moves: List[Dict[str, Any]]) -> str:
    by_fullmove: Dict[int, Dict[str, Optional[Dict[str, Any]]]] = {}
    for mv in moves:
        slot = by_fullmove.setdefault(mv["fullmove"], {"white": None, "black": None})
        slot[mv["side"]] = mv

    groups = []
    for fullmove in sorted(by_fullmove.keys()):
        slot = by_fullmove[fullmove]
        white_cell = _move_cell_html(slot.get("white"))
        black_cell = _move_cell_html(slot.get("black"))
        groups.append(
            f'<span class="mv-group"><span class="mv-no">{fullmove}.</span>'
            f'{white_cell}{black_cell}</span>'
        )
    return "".join(groups)


def _move_cell_html(mv: Optional[Dict[str, Any]]) -> str:
    if mv is None:
        return ""
    classification = mv["classification"]
    color = PALETTE.get(classification, "#888")
    symbol = SYMBOLS.get(classification, "")
    san = html.escape(mv["san"])
    sym_html = f'<span class="sym">{symbol}</span>' if symbol else ""
    title = (f"{classification} · cpl {mv['cpl']} · "
             f"win% loss {mv['winperc_loss']:.1f}")
    return (f'<span class="movecell" data-ply="{mv["ply"]}" '
            f'style="color:{color}" title="{html.escape(title)}">'
            f'{san}{sym_html}</span>')


def _build_legend_html(moves: List[Dict[str, Any]]) -> str:
    present = {mv["classification"] for mv in moves}
    items = []
    for cls in PALETTE:
        if cls not in present:
            continue
        sym = SYMBOLS.get(cls, "")
        label = cls.replace("_", " ") + (f" {sym}" if sym else "")
        items.append(
            f'<span class="item"><span class="sw" style="background:{PALETTE[cls]}"></span>'
            f'{html.escape(label)}</span>'
        )
    return f'<div class="legend">{"".join(items)}</div>' if items else ""


def _build_critical_moments_html(critical_moments: List[Dict[str, Any]]) -> str:
    if not critical_moments:
        return '<div class="muted">No critical moments detected — a clean game.</div>'
    items = []
    for cm in critical_moments:
        tag = _class_tag(cm["classification"])
        missed = ' <span class="miss">&mdash; missed a win</span>' if cm.get("missed_win") else ""
        items.append(
            f'<div class="crit-item" data-ply="{cm["ply"]}">'
            f'<div class="headline">Move {cm["fullmove"]} ({html.escape(cm["side"])}): '
            f'<b>{html.escape(cm["san"])}</b> {tag}</div>'
            f'<div class="detail">Best was {html.escape(cm.get("best_move_san") or "?")}. '
            f'Win% {cm["winperc_before"]:.1f} &rarr; {cm["winperc_after"]:.1f}{missed}</div>'
            f'</div>'
        )
    return "".join(items)


def _build_coach_section_html(coach_text: Optional[str]) -> str:
    if not coach_text:
        return ('<div class="panel muted">No coaching narrative for this report &mdash; '
                'run with an Anthropic API key (or read the brief) for coaching.</div>')
    return (f'<div class="panel"><h2>Coaching<span class="badge">AI</span></h2>'
            f'<div class="md">{_render_markdown(coach_text)}</div></div>')


# --------------------------------------------------------------------------- #
# Inline SVG chart helpers (no CDN — kept deliberately simple)                #
# --------------------------------------------------------------------------- #

def _svg_bar_chart(
    labels: List[str],
    values: List[Optional[float]],
    *,
    width: int = 480,
    height: int = 200,
    color: str = "#3b6ea5",
    fmt: str = "{:.1f}",
) -> str:
    n = len(labels)
    if n == 0:
        return '<div class="muted">No data.</div>'
    pad_left, pad_bottom, pad_top = 30, 24, 12
    plot_w = width - pad_left - 10
    plot_h = height - pad_bottom - pad_top
    clean = [v if v is not None else 0.0 for v in values]
    vmax = max([*clean, 1.0])
    bar_w = plot_w / n
    bars = []
    for i, (label, v) in enumerate(zip(labels, values)):
        val = v if v is not None else 0.0
        bar_h = 0 if vmax == 0 else (val / vmax) * plot_h
        x = pad_left + i * bar_w + bar_w * 0.15
        w = bar_w * 0.7
        y = pad_top + (plot_h - bar_h)
        text = fmt.format(v) if v is not None else "—"
        bars.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{bar_h:.1f}" '
            f'fill="{color}" rx="2"/>'
            f'<text x="{x + w/2:.1f}" y="{y - 4:.1f}" font-size="11" text-anchor="middle" '
            f'fill="currentColor">{html.escape(text)}</text>'
            f'<text x="{x + w/2:.1f}" y="{height - 6}" font-size="11" text-anchor="middle" '
            f'fill="currentColor">{html.escape(label)}</text>'
        )
    axis = (f'<line x1="{pad_left}" y1="{pad_top + plot_h:.1f}" '
            f'x2="{width - 10}" y2="{pad_top + plot_h:.1f}" stroke="currentColor" '
            f'stroke-opacity="0.3"/>')
    return (f'<svg viewBox="0 0 {width} {height}" width="100%" '
            f'style="max-width:{width}px;color:inherit">{axis}{"".join(bars)}</svg>')


def _svg_line_chart(
    values: List[float],
    *,
    width: int = 560,
    height: int = 200,
    color: str = "#3b6ea5",
) -> str:
    n = len(values)
    if n == 0:
        return '<div class="muted">No data.</div>'
    pad = 24
    plot_w = width - 2 * pad
    plot_h = height - 2 * pad
    vmin, vmax = min(values), max(values)
    if vmax == vmin:
        vmax = vmin + 1
    step = plot_w / max(1, n - 1)

    points = []
    for i, v in enumerate(values):
        x = pad + i * step
        y = pad + plot_h - ((v - vmin) / (vmax - vmin)) * plot_h
        points.append((x, y))

    path = " ".join(f"{'M' if i==0 else 'L'}{x:.1f},{y:.1f}" for i, (x, y) in enumerate(points))
    dots = "".join(
        f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="{color}"><title>{v:.1f}</title></circle>'
        for (x, y), v in zip(points, values)
    )
    return (f'<svg viewBox="0 0 {width} {height}" width="100%" '
            f'style="max-width:{width}px;color:inherit">'
            f'<path d="{path}" fill="none" stroke="{color}" stroke-width="2"/>{dots}</svg>')


# --------------------------------------------------------------------------- #
# Aggregate report                                                            #
# --------------------------------------------------------------------------- #

_PHASES = ("opening", "middlegame", "endgame")


def build_aggregate_report(games: List[Dict[str, Any]], username: str) -> str:
    """
    `games` is a list of enriched analyses, each additionally carrying the
    user-relative keys cli.py attaches: `_user_color`, `_user_result`,
    `_end_time`, `_eco`, `_opening` (see cli.py's `_with_user_context`).
    """
    usable = [g for g in games if g.get("_user_color") in ("white", "black")]

    phase_panel = _aggregate_phase_loss_panel(usable)
    blunder_panel = _aggregate_blunder_timing_panel(usable)
    trend_panel = _aggregate_accuracy_trend_panel(usable)
    opening_panel = _aggregate_by_opening_panel(usable)
    dist_panel = _aggregate_label_distribution_panel(usable)

    return f"""<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(username)} — chess-coach dashboard</title>
<style>{BASE_CSS}
.grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(420px, 1fr)); gap: 18px; }}
th {{ border-bottom: 1px solid var(--border); font-size: 12px; text-transform: uppercase;
      letter-spacing: 0.04em; color: var(--muted); }}
td {{ border-bottom: 1px solid var(--border); }}
tr:last-child td {{ border-bottom: none; }}
</style>
</head>
<body>
<div class="wrap">
<div class="panel">
  <h1>{html.escape(username)} <span class="muted">&mdash; aggregate dashboard</span></h1>
  <div class="stats">
    <div class="stat" style="flex:0 0 auto; min-width:160px;">
      <div class="num">{len(usable)}</div><div class="lbl">Games analysed</div>
    </div>
  </div>
</div>
<div class="grid">
  {phase_panel}
  {blunder_panel}
  {trend_panel}
  {dist_panel}
</div>
{opening_panel}
<div class="footer">Generated by chess-coach &mdash; a local, self-hosted analysis tool</div>
</div>
</body></html>
"""


def _aggregate_phase_loss_panel(games: List[Dict[str, Any]]) -> str:
    sums = {p: 0.0 for p in _PHASES}
    counts = {p: 0 for p in _PHASES}
    for g in games:
        color = g["_user_color"]
        loss = g["summary"]["phase_avg_winperc_loss"][color]
        for p in _PHASES:
            v = loss.get(p)
            if v is not None:
                sums[p] += v
                counts[p] += 1

    averages = {p: (sums[p] / counts[p] if counts[p] else None) for p in _PHASES}
    labels = [p.capitalize() for p in _PHASES]
    values = [averages[p] for p in _PHASES]

    worst = max((p for p in _PHASES if averages[p] is not None),
                key=lambda p: averages[p], default=None)
    headline = (f"You lose the most win% in the <b>{worst}</b>."
                if worst else "Not enough data yet.")

    chart = _svg_bar_chart(labels, values, color="#ca3431")
    return f"""<div class="panel">
  <h2>Where you lose</h2>
  <div class="muted" style="margin-bottom:8px;">Average win% lost per phase</div>
  {chart}
  <div style="margin-top:8px;">{headline}</div>
</div>"""


def _aggregate_blunder_timing_panel(games: List[Dict[str, Any]]) -> str:
    bucket_size = 5
    buckets: Dict[int, int] = {}
    for g in games:
        color = g["_user_color"]
        for mv in g["moves"]:
            if mv["side"] != color:
                continue
            if mv["classification"] not in ("mistake", "blunder"):
                continue
            b = (mv["fullmove"] - 1) // bucket_size
            buckets[b] = buckets.get(b, 0) + 1

    if not buckets:
        chart = '<div class="muted">No mistakes or blunders found — nice.</div>'
        headline = ""
    else:
        max_b = max(buckets)
        labels = [f"{b*bucket_size+1}-{(b+1)*bucket_size}" for b in range(max_b + 1)]
        values = [float(buckets.get(b, 0)) for b in range(max_b + 1)]
        chart = _svg_bar_chart(labels, values, color="#e58f2a", fmt="{:.0f}")
        worst_bucket = max(buckets, key=lambda b: buckets[b])
        headline = (f"Most mistakes/blunders happen around moves "
                    f"{worst_bucket*bucket_size+1}-{(worst_bucket+1)*bucket_size}.")

    return f"""<div class="panel">
  <h2>Blunder timing</h2>
  <div class="muted" style="margin-bottom:8px;">Mistakes + blunders by move number</div>
  {chart}
  <div style="margin-top:8px;">{headline}</div>
</div>"""


def _aggregate_accuracy_trend_panel(games: List[Dict[str, Any]]) -> str:
    ordered = sorted(games, key=lambda g: g.get("_end_time") or 0)
    values = []
    for g in ordered:
        color = g["_user_color"]
        acc = g["summary"]["accuracy"][color]
        if acc is not None:
            values.append(acc)

    chart = _svg_line_chart(values, color="#5c8bb0") if values else \
        '<div class="muted">No data.</div>'
    return f"""<div class="panel">
  <h2>Accuracy trend</h2>
  <div class="muted" style="margin-bottom:8px;">Your accuracy per game, oldest to newest</div>
  {chart}
</div>"""


def _aggregate_by_opening_panel(games: List[Dict[str, Any]]) -> str:
    groups: Dict[str, Dict[str, Any]] = {}
    for g in games:
        color = g["_user_color"]
        eco = g.get("_eco") or "?"
        name = g.get("_opening") or "Unknown opening"
        key = f"{eco} {name}".strip()
        slot = groups.setdefault(key, {"games": 0, "wins": 0, "acc_sum": 0.0, "acc_n": 0})
        slot["games"] += 1
        if g.get("_user_result") == "win":
            slot["wins"] += 1
        acc = g["summary"]["accuracy"][color]
        if acc is not None:
            slot["acc_sum"] += acc
            slot["acc_n"] += 1

    rows = []
    for key, slot in sorted(groups.items(), key=lambda kv: kv[1]["games"], reverse=True):
        win_rate = 100.0 * slot["wins"] / slot["games"] if slot["games"] else 0.0
        avg_acc = slot["acc_sum"] / slot["acc_n"] if slot["acc_n"] else None
        rows.append(
            f"<tr><td>{html.escape(key)}</td><td>{slot['games']}</td>"
            f"<td>{win_rate:.0f}%</td>"
            f"<td>{avg_acc:.1f}</td></tr>" if avg_acc is not None else
            f"<tr><td>{html.escape(key)}</td><td>{slot['games']}</td>"
            f"<td>{win_rate:.0f}%</td><td>—</td></tr>"
        )

    if not rows:
        body = '<div class="muted">No data.</div>'
    else:
        body = (
            "<table><thead><tr><th>Opening</th><th>Games</th>"
            "<th>Win rate</th><th>Avg accuracy</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table>"
        )

    return f"""<div class="panel">
  <h2>By opening</h2>
  {body}
</div>"""


def _aggregate_label_distribution_panel(games: List[Dict[str, Any]]) -> str:
    totals = {label: 0 for label in PALETTE.keys()}
    for g in games:
        color = g["_user_color"]
        for label, n in g["summary"]["counts"][color].items():
            totals[label] = totals.get(label, 0) + n

    labels = list(totals.keys())
    values = [float(totals[l]) for l in labels]
    chart = _svg_bar_chart(labels, values, color="#81b64c", fmt="{:.0f}")
    return f"""<div class="panel">
  <h2>Label distribution</h2>
  <div class="muted" style="margin-bottom:8px;">Every move you've played, by classification</div>
  {chart}
</div>"""
