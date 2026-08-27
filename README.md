# chess-coach

A local, self-hosted chess analysis tool. Pulls your games (Chess.com's free
public API, or a pasted/loaded PGN), runs Stockfish, and produces a
self-contained interactive HTML report — a single-game deep-dive and an
aggregate dashboard across your history. No accounts, no hosting, no
subscriptions. Bring your own Stockfish and (optionally) your own Anthropic
API key.

## Setup

```bash
pip install -r requirements.txt
```

**Stockfish** (separate binary, auto-detected on PATH / `STOCKFISH_PATH` /
common install locations):

```
macOS:          brew install stockfish
Debian/Ubuntu:  sudo apt install stockfish
Windows:        download from stockfishchess.org, add to PATH or set STOCKFISH_PATH
```

## Usage

### Web UI (no flags to remember)

```bash
python cli.py serve            # opens http://127.0.0.1:8000 in your browser
python cli.py serve --port 9000 --no-open
```

A single form: enter your Chess.com username, pick **Single game** or **Full
history**, optionally tweak time control / engine speed / coaching, and hit
**Analyse**. It runs the exact same pipeline as the CLI below and shows the
report when it's done (progress prints to the terminal — a full history can
take a few minutes). Everything stays local; nothing is hosted.

### CLI

```bash
# Analyse one of your Chess.com games (most recent by default)
python cli.py game --user <chess.com-username>
python cli.py game --user <chess.com-username> --last 5      # 5th most recent game
python cli.py game --user <chess.com-username> --index 0     # 0-based, newest first

# Analyse a PGN directly
python cli.py game --pgn game.pgn
python cli.py game --pgn-string "1. e4 e5 2. Nf3 ..."

# Dashboard across your recent history
python cli.py aggregate --user <chess.com-username> --last 20
```

Common options (both subcommands):

```
--depth 18 --threads 1 --multipv 2      # Stockfish knobs
--coach {auto,api,claude_code,off}      # see Coaching below
--model <id>                            # Anthropic model override
--time-class {bullet,blitz,rapid,daily}
--out reports/  --open / --no-open
--no-cache --refresh
--engine-path <path>
```

**Speed vs. accuracy:** depth 18 single-threaded is ≈25–35s/game and what the
labels were tuned against. Depth 15 + `--threads 2` (~10–15s/game) is a good
faster default — plenty accurate for spotting blunders, but a move can look
like a mistake at depth 12 and be best at depth 18, so lower depths can shift
borderline labels (inaccuracy vs. good, etc.).

## Caching

Engine analysis is slow, so every analysed game is cached at
`.cache/<key>.json` keyed by its Chess.com URL (or a hash of the PGN for
pasted games). A cache hit skips Stockfish entirely. Use `--no-cache` to
bypass caching for one run, or `--refresh` to force a fresh analysis and
overwrite the cache entry.

## Coaching (`--coach`)

The written coaching layer is entirely optional — every report is complete
without it.

- `off` — no coaching section at all.
- `auto` (default) — uses the Anthropic API if `ANTHROPIC_API_KEY` is set,
  otherwise falls back to brief mode.
- `api` — forces the Anthropic API path; errors clearly if no key is set.
- `claude_code` — always brief mode, even if a key is set.

**Brief mode** (the zero-key path) writes
`reports/<game>.coach-brief.md` — a markdown digest of the summary, critical
moments, and per-phase win% loss, plus a ready-to-use prompt. Open it in
Claude Code (or paste it to any model) and ask it to write the coaching —
you get the same write-up without needing an API key.

**API mode** calls the Anthropic Messages API with just that same digest
(never the full move-by-move JSON) and writes the narrative straight into
the HTML report. Set `ANTHROPIC_API_KEY`, or pass `--model` / set
`ANTHROPIC_MODEL` to override the default model.

**Setting the key:** copy `.env.example` to `.env` and fill in
`ANTHROPIC_API_KEY` (and optionally `ANTHROPIC_MODEL`) — `cli.py` loads it
automatically via `python-dotenv` if installed. `.env` is gitignored, so
your key never gets committed. No `python-dotenv`? `export ANTHROPIC_API_KEY=...`
in your shell works exactly the same.

## Judgment thresholds

Move classification, sacrifice/brilliant detection, and phase boundaries
live in `analyze.py` as named constants (`BLUNDER`, `MISTAKE`,
`SAC_MATERIAL`, `PHASE_ENDGAME_MATERIAL`, etc.) — see the table in
`SPEC.md` section 7 for the full list and current values. Tune them there if
you want a stricter or looser read; `analyze.py` and `engine.py` are the
validated judgment/engine layers and shouldn't otherwise need changes.

## Reports

Reports are single self-contained HTML files — every board position is
pre-rendered to inline SVG, there's no CDN or network access at view time,
and they open fine straight off disk in any browser.

- **Single game**: board with move-stepping (prev/next, slider, or click a
  move), an eval bar, a colour-coded move list, both players' accuracy, and
  the critical moments.
- **Aggregate**: where you lose win% by phase, blunder timing by move
  number, an accuracy trend, a by-opening breakdown, and your overall label
  distribution — pulled from your side of each analysed game.

## Testing

```bash
pip install pytest
pytest tests/
```

Two regression guards protect the judgment layer:
- `opera.pgn` — 16.Qb8+ (the Opera Game queen sacrifice) must classify as
  `brilliant`. Runs against the committed `opera_eval.json` engine-JSON
  fixture, so it needs no Stockfish.
- `messy.pgn` — must produce no brilliants (false-positive guard) and must
  reach the endgame phase. This one does need Stockfish (no committed
  fixture) and is skipped automatically if it isn't installed.

## Layout

```
engine.py    # Stockfish evaluation layer (do not modify)
analyze.py   # move classification / phases / critical moments (do not modify)
fetch.py     # Chess.com API + PGN input -> normalized games
coach.py     # optional LLM narrative (Claude Code / API key / off)
report.py    # enriched JSON -> self-contained HTML (+ a small Markdown renderer)
webui.py     # stdlib-only localhost form UI (`cli.py serve`)
cli.py       # glue + caching + progress; the entry point
.cache/      # per-game analysis cache (gitignored)
reports/     # output HTML + coach briefs (gitignored)
```
