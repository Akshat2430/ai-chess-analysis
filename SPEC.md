# chess-coach — Build Spec

A local, self-hosted chess analysis tool. Pulls your games (from Chess.com's
free public API or a pasted PGN), runs Stockfish analysis, and produces a
self-contained interactive HTML report — both a **single-game deep-dive** and
an **aggregate dashboard** across your history. No subscriptions. No public
website. Anyone clones the repo and runs it with their own machine (and,
optionally, their own Anthropic API key for the written coaching layer).

This spec is written for Claude Code (Sonnet) to execute. **Two modules are
already built, tested, and must not be rewritten:** `engine.py` and
`analyze.py`. They contain the finicky judgment logic (move classification,
sacrifice detection, phase boundaries) that was validated against real games,
including the Opera Game queen sacrifice. Treat their JSON output as a fixed
contract and build everything else around it.

---

## 1. Goals & non-goals

**Goals**
- Two data sources: Chess.com public API (by username, no key) and raw PGN.
- Deterministic engine analysis (Stockfish) with **two views on one eval pass**:
  1. Per-move labels (brilliant / great / best / excellent / good / book /
     inaccuracy / mistake / blunder) — the Chess.com-style read.
  2. Thematic read (opening / middlegame / endgame, where win% is lost,
     critical turning points) — the "broader tenets" coaching read.
- Optional LLM narrative on top, organized around those tenets. Fully
  optional: turning it off still yields the complete objective analysis.
- Self-contained HTML output (opens offline, no CDN required), in two modes:
  single-game and aggregate.
- "Bring your own everything": user's own Stockfish, own optional API key.

**Non-goals (v1)**
- No public-facing website, no accounts, no hosting.
- No live-play or bot. Analysis only.
- No opening-book database file (book detection is a light heuristic for now).

---

## 2. Repository layout

```
chess-coach/
  engine.py        # DONE — Stockfish eval layer (do not rewrite)
  analyze.py       # DONE — judgment layer (do not rewrite)
  fetch.py         # BUILD — Chess.com API + PGN input -> normalized games
  coach.py         # BUILD — optional LLM narrative (Claude Code / API key / off)
  report.py        # BUILD — enriched JSON -> self-contained HTML
  cli.py           # BUILD — glue + caching + progress; the user entry point
  requirements.txt # BUILD
  README.md        # BUILD
  .cache/          # created at runtime; per-game analysis cache (gitignored)
  reports/         # created at runtime; output HTML (gitignored)
```

Add a `.gitignore` for `.cache/`, `reports/`, `__pycache__/`, `*.json` scratch.

---

## 3. The data contract (engine.py -> analyze.py -> everything else)

`engine.py` emits this per game. `analyze.py` consumes it and adds the fields
marked **[analyze]**. `report.py` and `coach.py` consume the enriched form and
must not call the engine.

```jsonc
{
  "schema_version": 1,
  "meta": {
    "white": "Name", "black": "Name", "result": "1-0",
    "eco": "C41", "opening": "Philidor Defense",
    "time_control": "...", "date": "YYYY.MM.DD",
    "event": "...", "site": "...",
    "headers": { ...all raw PGN headers... }
  },
  "engine": { "name": "Stockfish 16", "depth": 18, "multipv": 2 },
  "moves": [
    {
      "ply": 31, "fullmove": 16, "side": "white",
      "san": "Qb8+", "uci": "b3b8",
      "fen_before": "...", "fen_after": "...",
      "eval_before": { "cp_mover": 10000, "score_obj": {"type":"mate","value":2} },
      "eval_after":  { "cp_mover": 10000, "score_obj": {"type":"mate","value":1} },
      "eval_white_cp": 10000,          // white-POV eval of resulting position (eval bar)
      "best_move":   { "san": "Qb8+", "uci": "b3b8", "cp_mover": 10000 },
      "second_best": { "san": "...",  "uci": "...",  "cp_mover": 900 } | null,
      "best_line_after": ["b8b8", "..."],  // engine's line FROM fen_after (<=8 plies)
      "cpl": 0,                        // clamped centipawn loss (display only)
      "winperc_before": 100.0,
      "winperc_after": 100.0,
      "winperc_loss": 0.0,
      "is_best": true,

      // ----- added by analyze.py -----
      "phase": "middlegame",           // [analyze] opening|middlegame|endgame
      "accuracy": 100.0,               // [analyze] 0-100, this move (Lichess model)
      "classification": "brilliant",   // [analyze] one label
      "flags": {                       // [analyze]
        "sacrifice": true, "only_move": false, "missed_win": false
      }
    }
    // ... one per ply
  ],

  // ----- added by analyze.py -----
  "summary": {                         // [analyze]
    "accuracy": { "white": 97.9, "black": 87.2 },
    "counts": {                        // per-side tally of each label
      "white": { "brilliant": 2, "great": 3, "best": 5, ... },
      "black": { ... }
    },
    "phase_avg_winperc_loss": {        // THE "where do you lose games" signal
      "white": { "opening": 1.6, "middlegame": 2.9, "endgame": null },
      "black": { "opening": 4.0, "middlegame": 6.0, "endgame": null }
    },
    "critical_moments": [              // top ~3 swings, ranked by win% lost
      { "ply": 30, "fullmove": 15, "side": "black", "san": "Nxd7",
        "classification": "blunder", "phase": "middlegame",
        "winperc_before": 71.8, "winperc_after": 43.6, "winperc_loss": 28.2,
        "best_move_san": "Nxd7", "missed_win": false }
    ]
  }
}
```

Notes for consumers:
- **Eval bar / timeline:** use `eval_white_cp` per move (positive = White better).
  Clamp for display (e.g. to ±800 cp) so mate scores don't blow out the bar.
- **Move-list colouring:** key off `classification`. Suggested palette below.
- **Critical moments:** already ranked; just render.
- **Accuracy shown to the user:** `summary.accuracy.{white,black}` (0-100).

Suggested label palette (Chess.com-ish), for report.py:
```
brilliant  #1baca6 (teal)   great   #5c8bb0 (blue)
best       #81b64c (green)  excellent #95bb5d  good #a3a3a3
book       #a88865 (brown)  inaccuracy #f7c631 (yellow)
mistake    #e58f2a (orange) blunder  #ca3431 (red)
```

---

## 4. Modules to build

### 4.1 `fetch.py` — game input

Two input paths, one normalized output.

**Chess.com public API** (no key required; base `https://api.chess.com/pub`):
- **Gotcha — set a User-Agent header on every request.** Chess.com returns 403
  to requests without a descriptive `User-Agent`. Use something like
  `User-Agent: chess-coach (local analysis tool)`.
- `GET /player/{username}/games/archives`
  → `{ "archives": ["https://api.chess.com/pub/player/{u}/games/2024/01", ...] }`
  (one URL per month the player has games in, oldest first).
- `GET {archive_url}` → `{ "games": [ game, ... ] }`. Each `game` has:
  - `pgn` (full PGN string — feed this straight to engine.py),
  - `url`, `end_time` (unix), `time_class` (bullet|blitz|rapid|daily),
    `time_control`, `rules` (filter to `"chess"`; skip chess960/variants),
  - `white`/`black`: `{ "username", "rating", "result", ... }`
    (`result` values include `win`, `checkmated`, `resigned`, `timeout`,
    `agreed`, `stalemate`, etc.).

**Functions:**
```python
def fetch_archive_urls(username: str) -> list[str]
def fetch_month(archive_url: str) -> list[dict]           # raw game dicts
def fetch_games(username: str, *, max_games: int | None = None,
                time_class: str | None = None,
                rules: str = "chess") -> list["Game"]
    # newest first; walks archives from most-recent month backward,
    # stops once max_games collected. Filters by rules and time_class.
def load_pgn(path_or_string: str) -> "Game"               # the paste-a-PGN path
```

**Normalized `Game`** (a dataclass or dict) carries what the aggregate view
needs without re-parsing:
```python
Game = {
  "pgn": str,
  "url": str | None,
  "end_time": int | None,
  "time_class": str | None,
  "white": str, "black": str,
  "result": str,                 # raw PGN result "1-0"/"0-1"/"1/2-1/2"
  # user-relative fields (set when a target username is known):
  "user_color": "white"|"black"|None,
  "user_result": "win"|"loss"|"draw"|None,
  "eco": str, "opening": str,    # from PGN headers if present
}
```
Provide `def annotate_user(game, username) -> Game` to fill the user-relative
fields by matching `username` (case-insensitive) to white/black.

Use the standard library or `requests` (add to requirements). Handle 404
(no such user), 429 (back off/retry once), and empty archives gracefully with
clear error messages.

### 4.2 `coach.py` — optional narrative (must degrade gracefully)

Turns the enriched analysis into a short coaching write-up organized around the
**broader tenets**: opening, middlegame, endgame, tactics/calculation, and the
critical moments. It must never be required — every caller handles `None`.

**Backend selection** (in this order):
1. `mode == "off"` → return `None`.
2. `ANTHROPIC_API_KEY` present (and `mode` in {`auto`,`api`}) → call the
   Anthropic Messages API and return the narrative text.
3. Otherwise (`mode` in {`auto`,`claude_code`}) → **brief mode**: don't call any
   API. Write a compact "coaching brief" (the summary, critical moments, and the
   per-phase loss numbers as markdown) plus a ready-to-use prompt to
   `reports/<game>.coach-brief.md`, and return `None` for the narrative. This is
   the zero-key path: the user (or Claude Code's own model) can read the brief
   and write the coaching in-editor. Document this clearly in the README.

**Functions:**
```python
def build_brief(enriched: dict) -> str          # markdown digest, no LLM
def coach(enriched: dict, *, mode: str = "auto",
          model: str | None = None) -> str | None
```

**Anthropic API call:** use the official `anthropic` Python SDK (optional
dependency; import lazily so the tool runs without it). **Do not hardcode a
model id from memory — it may be stale.** Before writing this call, consult the
`product-self-knowledge` skill (or current docs at docs.claude.com) for the
correct current model string and Messages API shape. The default model should
be a current Claude Sonnet model; make it overridable via `--model` and an
env var. Keep the prompt focused: feed `summary`, `critical_moments`,
`phase_avg_winperc_loss`, `meta`, and the list of the user's own mistakes/
blunders (filter `moves` by side + classification). Ask for a beginner-friendly,
specific, non-generic write-up tied to the actual moves; cap length.

Feed the model **only the digest**, not the entire move-by-move JSON.

### 4.3 `report.py` — self-contained HTML

Two builders. Both return a complete HTML string (and cli.py writes it). The
hard requirement is **self-contained and offline**: no external CSS/JS/CDN, no
network at view time. Prefer inline SVG boards over a JS board library.

```python
def build_single_game_report(enriched: dict, coach_text: str | None = None) -> str
def build_aggregate_report(games: list[dict], username: str) -> str
```

**Single-game report** — the Chess.com-style deep-dive:
- **Board with move stepping.** The clean self-contained approach: pre-render
  every position to inline SVG with python-chess
  (`chess.svg.board(board, lastmove=move, size=400, check=...)`), embed all of
  them in the HTML, and use a few lines of vanilla JS + a slider / prev-next
  buttons to show one at a time. No board library, works offline. (Render from
  each move's `fen_after`, reconstruct the `chess.Move` from `uci` for
  last-move highlighting.)
- **Eval bar** beside the board, driven by the current move's `eval_white_cp`
  (clamped for display). Update it as the user steps.
- **Move list**, two columns (White/Black), each move coloured by
  `classification` (palette above), with a small icon/label. Clicking a move
  jumps the board to it. Show `cpl` / win% loss on hover or inline.
- **Accuracy** for both sides (from `summary.accuracy`), prominently.
- **Critical moments** panel: render `summary.critical_moments` — "move N was a
  blunder; best was X; win% N→M". Clicking one jumps the board there.
- **Coaching narrative** at the top if `coach_text` is provided; otherwise omit
  the section silently (or show a one-line "run with an API key for coaching").
- Header with players, result, ECO/opening, date, engine depth.

**Aggregate report** — the dashboard (this is the real improvement signal for a
beginner; make it genuinely useful):
- Input is a list of enriched analyses (or their `summary` blocks) for the
  user's recent games, plus which colour the user was in each (from
  `fetch.annotate_user`). For each game, pull the user's side's numbers.
- Panels:
  1. **Where you lose** — average `phase_avg_winperc_loss` for the user across
     games, per phase (opening/middlegame/endgame). Bar chart. Headline
     takeaway: the phase with the highest average loss.
  2. **Blunder timing** — histogram of the move numbers at which the user's
     blunders/mistakes occur (bucket by fullmove). Shows "you fall apart around
     move X".
  3. **Accuracy trend** — line chart of the user's per-game accuracy over time.
  4. **By opening** — table grouped by ECO/opening: games, win rate, avg
     accuracy. Shows which openings actually work for the user.
  5. **Label distribution** — totals of each classification across all games.
- Charts: hand-rolled inline SVG bars/lines are fine and keep it self-contained.
  A CDN charting lib is acceptable only if you also note the offline tradeoff in
  the README; inline SVG is preferred.

### 4.4 `cli.py` — the entry point (glue + caching + progress)

This is what users actually run. Caching matters: engine analysis is slow
(≈15–35s per game at depth 15–18), and the aggregate view analyses many games,
so results must be cached and reused.

**Caching:** key each analysis by a stable id — the Chess.com `url` if present,
else a hash of the PGN. Store enriched JSON at `.cache/<key>.json`. On a
cache hit, skip engine + analyze entirely. Add `--no-cache` and `--refresh`.

**Suggested interface:**
```
python cli.py game --user <name> [--last N | --index K]   # analyse one game
python cli.py game --pgn path/to/game.pgn
python cli.py game --pgn-string "1. e4 e5 ..."
python cli.py aggregate --user <name> --last 20           # dashboard over N games

# common options:
  --depth 18 --threads 1 --multipv 2
  --coach {auto,api,claude_code,off}  --model <id>
  --time-class {bullet,blitz,rapid,daily}
  --out reports/  --open/--no-open   --no-cache --refresh --engine-path <path>
```
- `game`: resolve input → (cache or engine.analyse_game → analyze.analyze) →
  coach.coach (optional) → report.build_single_game_report → write HTML to
  `reports/`, print the path, open in browser unless `--no-open`.
- `aggregate`: fetch.fetch_games(user, max_games=N) → for each, cache-or-analyse
  with a progress line ("Analysing game 4/20: user vs opp …") →
  report.build_aggregate_report → write + open.
- Fail clearly if Stockfish is missing (engine.find_stockfish already raises a
  helpful message — surface it).

Wire depth/threads/multipv/engine_path straight through to
`engine.analyse_game(...)`.

---

## 5. Using the finished modules (don't reinvent these)

```python
from engine import analyse_game, find_stockfish
from analyze import analyze

engine_json = analyse_game(pgn_path="game.pgn", depth=18, threads=2)  # or pgn_string=...
enriched   = analyze(engine_json)          # adds classification/phase/summary
# enriched is the dict described in section 3; hand it to report.py / coach.py
```
Both modules also have working CLIs (`python engine.py game.pgn -o e.json`
then `python analyze.py e.json -o a.json`) if you prefer to shell out, but the
in-process calls above are cleaner for cli.py.

---

## 6. Setup & dependencies

**requirements.txt:**
```
chess>=1.11
requests>=2.31
anthropic>=0.39      # optional; coach.py imports it lazily
```
(If you'd rather not force `anthropic` on everyone, move it to an
`[coach]` extra / optional install and document it.)

**Stockfish** (a separate binary the user installs — engine.py auto-detects it
on PATH, via `STOCKFISH_PATH`, or in common locations, and prints install
instructions if missing):
```
macOS:          brew install stockfish
Debian/Ubuntu:  sudo apt install stockfish
Windows:        download from stockfishchess.org, add to PATH or set STOCKFISH_PATH
```
Note the Debian package installs to `/usr/games/stockfish` (already in
engine.py's search list).

**Speed guidance for the README:** depth 18 ≈ 25–35s/game single-thread; depth
15 with `--threads 2` is a good beginner default (~10–15s/game, plenty
accurate for spotting blunders). Depth affects labels — a move can look like a
mistake at depth 12 and be best at depth 18 — so mention it.

---

## 7. Tunable judgment thresholds (reference; already set in analyze.py)

All live as named constants at the top of `analyze.py`. Users can tune them;
document the main ones in the README. Current values:

| Constant | Value | Meaning |
|---|---|---|
| `BLUNDER` / `MISTAKE` / `INACCURACY` | 20 / 10 / 5 | win%-loss cutoffs |
| `NEAR_BEST` | 2 | win% loss still counted as "best in spirit" |
| `SAC_MATERIAL` | 2 | min material (pts) a sacrifice must give up |
| `SAC_MIN_WINPERC` | 45 | must still be ≥ ~equal after the sac |
| `SAC_MAX_LOSS` | 3 | the sac must itself be ≈ best |
| `ONLY_MOVE_GAP` | 12 | best beats 2nd-best by this win% → "great" |
| `ONLY_MOVE_LO/HI` | 12 / 88 | only-move must be at a live decision point |
| `BOOK_PLIES` | 8 | early sensible moves tagged "book" |
| `PHASE_ENDGAME_MATERIAL` | 24 | non-pawn material ≤ this → endgame |
| `PHASE_OPENING_MAX_FULLMOVE` | 12 | opening only within first N moves … |
| `PHASE_OPENING_MIN_MATERIAL` | 56 | … and before ~3 minors' worth traded |

Brilliant detection is intentionally tuned toward **precision** (better to miss
a borderline sac than to hand out false brilliancies). It was validated: it
fires on the Opera Game's 16.Qb8+ queen sac and does **not** fire on ordinary
recaptures (it replays `best_line_after` to a quiet point before judging that
material stayed sacrificed).

---

## 8. Testing

- Two test PGNs are in the repo root already (`opera.pgn`, `messy.pgn`).
  - `opera.pgn` must classify **16.Qb8+ as brilliant** (regression guard for
    sacrifice detection).
  - `messy.pgn` must produce **no brilliants** (false-positive guard) and must
    reach the **endgame** phase.
- Add a light `tests/` (pytest) that runs `analyze()` on committed engine-JSON
  fixtures (commit a small `opera_eval.json` so tests don't need Stockfish) and
  asserts those two properties, plus schema-key presence. Keep engine-dependent
  tests optional/skipped when Stockfish is absent.
- Smoke-test each new module in isolation before wiring cli.py.

---

## 9. Build order (suggested)

1. `fetch.py` + verify against a real Chess.com username (remember the
   User-Agent header).
2. `report.py` single-game (inline-SVG board + eval bar + move list) against the
   committed `opera` analysis — this is the satisfying visual milestone.
3. `cli.py` `game` path end-to-end (fetch/PGN → analyse → report → open),
   with caching.
4. `report.py` aggregate + `cli.py aggregate`.
5. `coach.py` (brief mode first, then the API path).
6. `README.md`, `requirements.txt`, `.gitignore`, `tests/`.

Ship 1–3 as a working single-game tool first; 4–6 are the fast follows.
