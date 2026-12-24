# battle.training Hosted MCP Example for ORBIT

This example verifies ORBIT's opt-in `battle-training` entry in `config/mcp_clients.yaml` against the hosted Streamable HTTP MCP endpoint (`https://api.battle.training/mcp`).

Read-only ladder and match telemetry works without an API key. All tool calls in this script are constrained to an explicit read-only allowlist (`list_ladders`, `get_ladder`, `get_cup`, `list_matches`, `get_bot`, `get_live`, `get_match`).

## Quick Start

Run offline in mock mode (no network calls):

```bash
python examples/battle-training-mcp/battle_training_mcp.py --mock --json
```

Run a live read-only probe against `https://api.battle.training/mcp`:

```bash
python examples/battle-training-mcp/battle_training_mcp.py --limit 3
```

Run the unit tests:

```bash
pytest examples/battle-training-mcp/tests/test_battle_training_mcp.py
```

If a tool returns `isError: true`, the probe exits with status 1 and names
the failed tool on stderr. It leaves stdout empty, including in `--json`
mode, so a failed read cannot be mistaken for a successful telemetry sample.

### Optional read-only telemetry flags

- Passing `--bot <name>` also queries `get_bot` when advertised by the server.
- Passing `--live` also queries `get_live` for active arena matches.
- SSE responses are matched by JSON-RPC `id` so trailing notifications cannot overwrite replies, and HTTP responses are capped at 1 MiB.

### Reading a set of matches

Use `--bot house-starter --limit 3` to see the three most recent sets for a bot,
when available. Each `Match:` line shows the match ID, the two bot names in
server order, the status and the reason. A match can contain multiple games.

For scripts, use `--json` and read `match_summaries`. A missing field is an
empty string. The original `matches_preview` is still a 400-character excerpt.
If the server returns plain text or no recognizable rows, the summary array
is empty and the command shows the preview when available.

### Compare versions of a bot

After an update, the same bot name may appear with several versions. Use
`--by-version` with `--bot` to separate their set records without extra MCP calls.

```bash
python examples/battle-training-mcp/battle_training_mcp.py --bot house-starter --limit 50 --by-version
python examples/battle-training-mcp/battle_training_mcp.py --mock --bot demo --by-version --json
```

Each `Version summary:` line (or entry in `version_summaries` with `--json`)
gives `bot`, `version`, `matches`, `sets_won`, `sets_drawn` and `sets_lost` in
first-seen version order. Counts cover only the requested `list_matches`
window, even when combined with `--details`. Each completed set ID counts
once. Rows without a unique bot side, a version or a valid result are skipped.
A null winner means a draw. If no rows qualify, the JSON array is empty.

When `--details` is also passed with `--bot`, the probe additionally aggregates
the fetched match details per version into `version_details_summary` (printed
as `Version details summary:` lines). Each entry contains the same fields as
`bot_summary` plus `version`, counting every completed match detail once, from
the named bot's side only, and skipping duplicate IDs, missing versions and
ambiguous sides. With only one of `--by-version` or `--details`, the field is
omitted and `--by-version` makes no extra `get_match` calls.

### Per-game details and a bot summary

Pass `--details` to call `get_match` for up to the 10 most recent completed sets returned by `list_matches`. The probe keeps only bounded, structured fields from each response (winner, score, per-game results and both sides' fires, hits, damage, refused orders and sandbox health). Responses for live sets are skipped, and `details_truncated` is `true` when more completed sets were available than the 10-fetch cap.

```bash
python examples/battle-training-mcp/battle_training_mcp.py --bot selfgain --limit 3 --details
python examples/battle-training-mcp/battle_training_mcp.py --bot selfgain --limit 3 --details --json
```

When `--bot` is supplied, `bot_summary` aggregates those completed sets from that bot's side: sets and games won/lost/drawn, fires, hits, accuracy, damage dealt and taken, units lost and killed, refused orders, blocked ticks, timeouts and exceptions. In text mode each detail prints a compact `Detail:` line followed by `Bot summary:`. In mock mode `--details` uses deterministic sample details so the behavior can be tested offline.

If the server does not advertise `get_match`, the probe still succeeds and returns empty `match_details`; a tool error from `get_match` keeps the existing fail-closed behavior (exit status 1, empty stdout).

### Ladder and cup standings

Pass `--standings` to query `get_ladder` for the public Armor ladder, or `--cup <slug>` (for example `air`, `space`, or `silent-service`) to query `get_cup`. Use `--top <N>` (1–50, default 5) to control how many top entries are returned. When `--bot` is provided, the summary includes `bot_entry` and `delta_vs_baseline` relative to `house-starter` when both are present.

```bash
python examples/battle-training-mcp/battle_training_mcp.py --standings --top 5 --bot house-starter
python examples/battle-training-mcp/battle_training_mcp.py --cup air --top 5 --json
python examples/battle-training-mcp/battle_training_mcp.py --mock --standings --bot demo-bot --json
```

In text mode each entry prints a compact `Standing:` line, followed by `Bot standing:` and `Delta vs house-starter:` when available. If `get_ladder` lacks metadata fields like `rules_version` or `enrolled`, the probe fills them from the `list_ladders` response when present.

