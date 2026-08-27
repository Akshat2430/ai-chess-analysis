"""
webui.py — a tiny localhost form UI for chess-coach.

Stdlib only (`http.server`). `python cli.py serve` starts this: it serves one
form — Chess.com username, single-game vs. full-history, and a few optional
knobs — then runs the *same* pipeline the CLI subcommands use and shows the
resulting report. No new dependencies, no hosting, nothing leaves your machine.

cli.py passes its `analyse_single` / `analyse_aggregate` functions in via
`serve(...)`, so this module never imports cli.py (no import cycle).
"""

from __future__ import annotations

import argparse
import html
import http.server
import os
import threading
import traceback
import urllib.parse
import webbrowser
from typing import Callable, Dict

from report import BASE_CSS

# Engine speed presets surfaced in the form -> (depth, threads). Mirrors the
# guidance in README ("Speed vs. accuracy").
SPEED_PRESETS = {
    "fast": (12, 2),
    "balanced": (15, 2),
    "thorough": (18, 1),
}

FORM_CSS = """
.card { max-width: 620px; margin: 0 auto; }
form { display: flex; flex-direction: column; gap: 18px; }
label.field { display: flex; flex-direction: column; gap: 6px; font-weight: 600; font-size: 14px; }
input[type=text], input[type=number], select, textarea {
  font: inherit; padding: 9px 11px; border: 1px solid var(--border);
  border-radius: 9px; background: var(--panel-2); color: var(--text); width: 100%;
}
textarea { min-height: 110px; resize: vertical; font-family: ui-monospace, Menlo, monospace; font-size: 13px; }
.hint { font-weight: 400; color: var(--muted); font-size: 12.5px; }
.modes { display: flex; gap: 10px; }
.modes label { flex: 1; border: 1px solid var(--border); border-radius: 11px; padding: 12px 14px;
               cursor: pointer; background: var(--panel-2); font-weight: 600; font-size: 14px; }
.modes label:has(input:checked) { border-color: var(--accent); background: var(--accent-soft); }
.modes .hint { display: block; margin-top: 3px; }
.modes input { margin-right: 7px; }
.row { display: flex; gap: 14px; }
.row > * { flex: 1; }
.field.check { flex-direction: row; align-items: center; gap: 9px; font-size: 14px; }
.field.check input { width: auto; }
button.go { font: inherit; font-weight: 650; font-size: 15px; padding: 12px 18px;
            border: none; border-radius: 10px; background: var(--accent); color: #fff; cursor: pointer; }
button.go:disabled { opacity: .6; cursor: progress; }
details summary { cursor: pointer; color: var(--accent); font-size: 13.5px; }
.status { color: var(--muted); font-size: 13px; min-height: 1.2em; }
.keynote { font-size: 12.5px; color: var(--muted); }
.err { border-left: 3px solid #ca3431; padding-left: 14px; }
.err pre { white-space: pre-wrap; font-size: 12px; color: var(--muted); overflow-x: auto; }
"""


def _page(title: str, body: str) -> str:
    return f"""<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>{BASE_CSS}{FORM_CSS}</style>
</head><body><div class="wrap">{body}</div></body></html>
"""


def _render_form(out_dir: str) -> str:
    has_key = bool(os.environ.get("ANTHROPIC_API_KEY"))
    key_note = (
        "An <code>ANTHROPIC_API_KEY</code> is set — coaching is written straight into the report."
        if has_key else
        "No <code>ANTHROPIC_API_KEY</code> found — coaching falls back to a Markdown brief "
        f"written to <code>{html.escape(out_dir)}/</code> that you can hand to Claude Code."
    )
    time_opts = "".join(
        f'<option value="{v}">{label}</option>'
        for v, label in [("", "Any"), ("bullet", "Bullet"), ("blitz", "Blitz"),
                         ("rapid", "Rapid"), ("daily", "Daily")]
    )
    body = f"""
<div class="panel card">
  <h1>chess-coach</h1>
  <div class="subtitle">Analyse your Chess.com games with Stockfish &mdash; no terminal flags.</div>
  <form method="post" action="/analyze" id="f" style="margin-top:20px;">

    <label class="field">Chess.com username
      <input type="text" name="username" autocomplete="username" autofocus
             placeholder="e.g. hikaru">
    </label>

    <div class="field">Analysis type
      <div class="modes">
        <label><input type="radio" name="mode" value="game" checked>Single game
          <span class="hint">Deep dive on one game</span></label>
        <label><input type="radio" name="mode" value="aggregate">Full history
          <span class="hint">Dashboard across recent games</span></label>
      </div>
    </div>

    <div class="row">
      <label class="field"><span id="count-label">Which game (1 = most recent)</span>
        <input type="number" name="count" min="1" value="1" id="count">
      </label>
      <label class="field">Time control
        <select name="time_class">{time_opts}</select>
      </label>
    </div>

    <label class="field">Engine speed
      <select name="speed">
        <option value="fast">Fast &mdash; depth 12, ~10s/game</option>
        <option value="balanced" selected>Balanced &mdash; depth 15, ~15s/game</option>
        <option value="thorough">Thorough &mdash; depth 18, ~30s/game</option>
      </select>
      <span class="hint">Lower depth can shift borderline move labels.</span>
    </label>

    <label class="field check">
      <input type="checkbox" name="coach" checked> Include AI coaching write-up
    </label>
    <div class="keynote">{key_note}</div>

    <details>
      <summary>&hellip;or paste a PGN instead of a username</summary>
      <textarea name="pgn" placeholder="1. e4 e5 2. Nf3 ..." style="margin-top:10px;"></textarea>
      <span class="hint">Single-game only. If filled, the username is ignored.</span>
    </details>

    <button class="go" type="submit" id="go">Analyse</button>
    <div class="status" id="status"></div>
  </form>
</div>
<script>
  var f = document.getElementById('f');
  var countLabel = document.getElementById('count-label');
  var count = document.getElementById('count');
  function syncMode() {{
    var agg = f.mode.value === 'aggregate';
    countLabel.textContent = agg ? 'How many recent games' : 'Which game (1 = most recent)';
    if (agg && count.value === '1') count.value = '20';
    if (!agg && count.value === '20') count.value = '1';
  }}
  f.addEventListener('change', function(e) {{ if (e.target.name === 'mode') syncMode(); }});
  f.addEventListener('submit', function() {{
    document.getElementById('go').disabled = true;
    document.getElementById('status').textContent =
      'Running Stockfish\\u2026 watch the terminal for progress. '
      + 'A full history can take a few minutes.';
  }});
</script>
"""
    return _page("chess-coach", body)


def _error_page(exc: Exception) -> str:
    body = f"""
<div class="panel card err">
  <h1>Analysis failed</h1>
  <p>{html.escape(str(exc)) or html.escape(exc.__class__.__name__)}</p>
  <pre>{html.escape(traceback.format_exc())}</pre>
  <p><a href="/">&larr; back to the form</a></p>
</div>
"""
    return _page("chess-coach — error", body)


def _args_from_form(form: Dict[str, str], out_dir: str) -> "tuple[str, argparse.Namespace]":
    """Translate the posted form into (mode, Namespace) that analyse_single /
    analyse_aggregate accept — the same shape argparse produces for the CLI."""
    username = form.get("username", "").strip()
    pgn_string = form.get("pgn", "").strip()
    mode = "aggregate" if form.get("mode") == "aggregate" else "game"

    if pgn_string:
        mode = "game"  # PGN paste is single-game only
    elif not username:
        raise ValueError("Enter a Chess.com username, or paste a PGN.")

    depth, threads = SPEED_PRESETS.get(form.get("speed", "balanced"), SPEED_PRESETS["balanced"])
    coach = "auto" if form.get("coach") in ("on", "true", "1") else "off"
    time_class = (form.get("time_class") or "").strip() or None

    try:
        count = int(form.get("count", "").strip() or 0)
    except ValueError:
        raise ValueError("'count' must be a whole number.")

    ns = argparse.Namespace(
        user=username or None,
        pgn=None,
        pgn_string=pgn_string or None,
        last=None,
        index=None,
        depth=depth,
        threads=threads,
        multipv=2,
        coach=coach,
        model=None,
        time_class=time_class,
        out=out_dir,
        open=False,
        no_cache=False,
        refresh=False,
        engine_path=None,
    )

    if mode == "aggregate":
        if not username:
            raise ValueError("Full-history analysis needs a Chess.com username.")
        ns.last = count if count > 0 else 20
    elif username:
        ns.last = max(1, count) if count > 0 else 1

    return mode, ns


def _make_handler(
    analyse_single: Callable[[argparse.Namespace], str],
    analyse_aggregate: Callable[[argparse.Namespace], str],
    out_dir: str,
) -> type:

    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = "chess-coach"

        def _html(self, body: str, code: int = 200) -> None:
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            path = urllib.parse.urlparse(self.path).path
            if path in ("/", "/index.html"):
                self._html(_render_form(out_dir))
            elif path.startswith("/reports/"):
                self._serve_report(path[len("/reports/"):])
            else:
                self._html(_page("Not found", '<div class="panel">Nothing here. '
                                 '<a href="/">Go to the form.</a></div>'), 404)

        def do_POST(self) -> None:  # noqa: N802
            if urllib.parse.urlparse(self.path).path != "/analyze":
                self._html(_page("Not found", '<div class="panel">Nothing here.</div>'), 404)
                return
            length = int(self.headers.get("Content-Length", 0) or 0)
            raw = self.rfile.read(length).decode("utf-8")
            form = {k: v[0] for k, v in urllib.parse.parse_qs(raw, keep_blank_values=True).items()}
            try:
                mode, ns = _args_from_form(form, out_dir)
                runner = analyse_aggregate if mode == "aggregate" else analyse_single
                report_path = runner(ns)
            except Exception as exc:  # surfaced to the browser as an error page
                print(f"Web request failed: {exc}")
                self._html(_error_page(exc), 400)
                return
            name = urllib.parse.quote(os.path.basename(report_path))
            self.send_response(303)
            self.send_header("Location", f"/reports/{name}")
            self.end_headers()

        def _serve_report(self, name: str) -> None:
            name = os.path.basename(urllib.parse.unquote(name))
            full = os.path.join(out_dir, name)
            if not name.endswith(".html") or not os.path.isfile(full):
                self._html(_page("Not found", '<div class="panel">No such report. '
                                 '<a href="/">Back to the form.</a></div>'), 404)
                return
            with open(full, "rb") as fh:
                data = fh.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, fmt: str, *args) -> None:
            pass  # the pipeline prints its own progress; keep the console clean

    return Handler


def serve(
    *,
    analyse_single: Callable[[argparse.Namespace], str],
    analyse_aggregate: Callable[[argparse.Namespace], str],
    host: str = "127.0.0.1",
    port: int = 8000,
    out_dir: str = "reports",
    open_browser: bool = True,
) -> None:
    os.makedirs(out_dir, exist_ok=True)
    handler = _make_handler(analyse_single, analyse_aggregate, out_dir)
    httpd = http.server.ThreadingHTTPServer((host, port), handler)
    url = f"http://{host}:{port}/"
    print(f"chess-coach web UI: {url}")
    print("Fill in the form in your browser. Ctrl-C here to stop.")
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping.")
    finally:
        httpd.server_close()
