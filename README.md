# pi & omp agent analytics dashboard

Local analytics over the JSONL session logs written by [`pi`](https://github.com/mariozechner/pi)
and `omp` agents: token and cost accounting, context-window composition, tool
behaviour and latency.

Everything is read from disk. Nothing is uploaded, and no number is invented:
a model with no known price costs `$0` and its tokens are reported as unpriced.

```
~/.pi/**.jsonl  ─┐
                 ├─ parser ─→ SQLite (WAL, pre-aggregated) ─→ FastAPI /api/* ─→ Astro islands
~/.omp/**.jsonl ─┘                    ↑                          /app  (static bundle)
                            price catalogues (LiteLLM, OpenRouter)
```

## Screens

<table>
  <tr>
    <td><img src=".screenshots/overview.png" alt="Overview: KPI strip over per-metric cards" width="400"></td>
    <td><img src=".screenshots/context.png" alt="Context composition as a category tree" width="400"></td>
  </tr>
  <tr>
    <td><img src=".screenshots/tools-tree.png" alt="Tools tree view with MCP calls grouped under their server" width="400"></td>
    <td><img src=".screenshots/pricing.png" alt="Price table showing where each rate came from" width="400"></td>
  </tr>
</table>

Everything is read and rendered locally; the Projects and Sessions pages show
your own working directories and session titles, and those never leave the
machine — they are deliberately left out of the screenshots above.

## Try it in one command

```bash
nix run github:C10udburst/pi-dashboard#gui     # serve, print the URL, open an app window
python gui.py                                  # same, from a checkout (runs npm build once)
```

`pi-stats-gui` is the quick way to look at the dashboard: it serves whatever
bundle is available (compiling one with `npm` when neither exists), starts the API
and static server on one port, waits for the first ingest to finish, prints the
address, and asks an installed Chromium-family browser (Chrome, Chromium, Brave,
Edge, Vivaldi, Opera) for an `--app=<url>` window so it reads as a small desktop
app instead of another tab. With no such browser it falls back to `xdg-open`, and
the URL is always printed, so it is equally useful over SSH.

```bash
pi-stats-gui --list-browsers                   # what it found
pi-stats-gui --no-browser --port 9000          # headless, print the URL only
pi-stats-gui --profile /tmp/pi-stats-profile   # throwaway browser profile
pi-stats-gui --rebuild --extra-agent ~/work/.pi
```

Any option it does not recognise is forwarded to the server, so
`--port`, `--db-path`, `--extra-agent`, `--no-pricing-refresh` and friends all
work here too.

## Run it

```bash
nix run github:C10udburst/pi-dashboard                      # :8000, scans ~/.pi and ~/.omp
nix run github:C10udburst/pi-dashboard#gui                   # same server + an app window
nix run github:C10udburst/pi-dashboard -- --port 9000 --root ~/.pi --root ~/.omp
docker run --rm -p 8000:8000 -v $HOME/.pi:/data/.pi:ro -v $HOME/.omp:/data/.omp:ro \
  -v pi-stats-db:/db ghcr.io/c10udburst/pi-stats:latest
```

Development:

```bash
nix develop                        # python env + nodejs, PYTHONPATH=backend
pytest -q                          # backend suite
cd frontend && npm install && npm run dev    # :4321, proxies /api to :8000
```

## What is measured

| question | source of truth |
| --- | --- |
| tokens per turn | the log's own `usage.input/output/cacheRead/cacheWrite/totalTokens` |
| cost per turn | `usage.cost.total` when the gateway reported it, else the price ladder below |
| context composition | replay of `session`/`message`/`compaction`/`context_edit` events, split by category |
| tool behaviour | `toolCall` blocks joined to their `toolResult` by `toolCallId` |
| latency | `durationMs` on assistant turns (LLM latency) and on tool results |
| agents | `root/agent`, e.g. `pi/agent`, `omp/agent`, `pi/web` — names repeat across roots |
| compactions | the summariser call a `compaction` entry bills, counted as its own metric |

Context categories are stored as **paths**, so the tree the dashboard draws comes
from the data instead of a fixed bucket list: `system_prompt`, `agents_md`,
`injected_context`, `user_messages`, `agent_messages`, `tools/{tool}` and, for
MCP, `tools/mcp/{server}/{tool}` — `tools > mcp > organizeer > list_tasks`.
A branch carries everything below it, which is what the context page and the
Tools/Projects **tree** tabs render. The logged
prompt-token total is authoritative; categories split that total by the
character weight of each item, so the parts always sum to what the gateway
billed. Compaction clears history but keeps the system prompt and project rules,
which is what the agent actually carries forward.

Tool calls receive the parent turn's tokens and cost in proportion to their
argument size — the only attribution the logs support — and are shown in a
separate "attributed" column so they are never confused with the model's own
usage.

### Reading a log that is still growing

A session file only ever gains lines at the end, so re-reading all 65 MB of a
long session to ingest the two lines written since the last poll is waste. The
checkpoint in `parsed_files` says where the last read stopped, and a resumed read
continues there:

- the parser's whole state — context bag, running totals, price samples, tool
  calls still waiting for a result — is folded into `parse_state`, and totals
  accumulate instead of being recomputed;
- `parse_tail_hash` digests the bytes just below the stored offset, so a rewritten
  or truncated tail re-reads the file;
- `parse_deep_hash` digests the file up to the last verified point and is rechecked
  once an hour of activity: the tail window alone cannot see an edit further up,
  this can, at the cost of one full read per file per interval;
- `parse_pricing` records the price table the rows were costed with, so a new
  price re-reads the file rather than mixing rates;
- a result logged after the pass that stored its call updates that row (matched
  by `events.tool_call_id`) instead of counting the call twice.

A resumed ingest lands exactly where a full re-parse lands — verified over a
46k-event corpus. When any check doubts the checkpoint, the file is read whole,
which is always correct; `--reparse` does so unconditionally.

## Where prices come from

1. **the gateway's own report** — `usage.cost.total`, used verbatim (`source=provider`);
2. **rates learned from those reports** — ratios between `usage.cost` components
   per model, replayed onto turns the gateway never priced (`priority 40`);
3. **the agent's own config** — `~/.pi/<agent>/models.json` cost blocks (`priority 30`);
4. **public catalogues** — OpenRouter (`priority 20`) and the LiteLLM price list
   (`priority 10`), refreshed every 6 h and cached in the database;
5. **nothing** — the model stays unpriced: `$0`, `cost_source=unknown`, and its
   tokens counted in *Priced tokens* coverage on the overview.

`~/.pi/<agent>/litellm-models.json` is deliberately **not** read. An extension
generates it from whatever router it fronts, so it drifts and says nothing about
what the operator pays; nothing in the cost or utilisation math depends on it.

Manual overrides (`PUT /api/pricing/{pattern}`, `priority 100`) win over all of
the above and are editable from the Pricing page.

## HTTP API

| endpoint | purpose |
| --- | --- |
| `GET /api/health` | counts, roots, scheduler backend, last ingest |
| `GET /api/filters` | facet catalogue (agents, gateways, models, projects), date bounds, metric list |
| `GET /api/stats/summary` | KPI values with previous-window deltas, plus priced-token coverage |
| `GET /api/stats/timeseries` | per-bucket series (`bucket=hour\|day\|week\|month`), optional split by `model/gateway/tool/role/agent/path` |
| `GET /api/stats/context-composition` | avg-turn or peak context footprint by category |
| `GET /api/tables/{tools,models,gateways,projects,agents}` | sortable, offset-paged rows with sparklines and duration percentiles; `total_rows` counts the whole result, `limit=0` returns it in one page |
| `GET /api/sessions` | newest sessions matching the filters |
| `GET/PUT/DELETE /api/pricing[/{pattern}]` | price table, sources, manual overrides |
| `GET /api/pricing/resolved/{model}` | how a model id resolves today |
| `POST /api/sync` | rescan and ingest now; `?force=true` re-parses every file, ignoring the mtime+size shortcut and the stored read positions (the footer's **force re-read** button) |

All read endpoints accept `start_date`, `end_date`, `agent`, `gateway`, `model`,
`path` — the scope is always whole days (`events.date_bucket`), whatever grain the
series is cut into. `bucket=hour` labels are `YYYY-MM-DD HH` in UTC and fold a
timestamp's own offset into it; a window wider than 60 days lists only the hours
that hold events, because a dense axis over months would be ~9k empty labels per
card.

`/api/filters` also lists each metric's capabilities so the UI never
offers a split that would come back empty:

* `tool_groupable` — true for metrics whose rows are tool rows (calls, errors,
  error rate, durations) and for tokens/cost, which the parser attributes to the
  calls a turn made; false for per-turn counters such as input tokens, which no
  single tool owns;
* `average` — ratios and means are plotted for the top groups only, because
  folding the tail into one series would invent a ratio nobody measured. The card
  says `top 10 of 34` when groups were left out.

## Configuration

CLI flags win over environment variables, which win over defaults.

| flag | env | default |
| --- | --- | --- |
| `--extra-agent DIR` (aliases `--agent-dir`, `--root`, `--pi-dir`, `--omp-dir`), repeatable | `PI_STATS_ROOTS` | none, added to the defaults |
| `--no-default-agents` | `PI_STATS_DEFAULT_AGENTS=0` | defaults on: `~/.pi`, `~/.omp` (`/data/.pi`, `/data/.omp` in a container) |
| `--db-path` | `PI_STATS_DB_PATH` | `~/.local/share/pi-stats/pi-stats.db` (`/db/pi-stats.db` in a container) |
| `--static-dir` | `PI_STATS_STATIC_DIR` | bundled `pi_stats/frontend` |
| `--host`, `--port` | `PI_STATS_HOST`, `PI_STATS_PORT` | `127.0.0.1`, `8000` |
| `--poll-interval` | `PI_STATS_POLL_INTERVAL` | `60` s (`0` disables background scans) |
| `--context-limit` | `PI_STATS_CONTEXT_LIMIT` | `128000` (used when a model's window is unknown) |
| `--pricing-url` | `PI_STATS_PRICING_URLS` | LiteLLM + OpenRouter |
| `--no-pricing-refresh`, `--no-sync-on-startup` | `PI_STATS_REFRESH_PRICING`, `PI_STATS_SYNC_ON_STARTUP` | on |
| `--sync-only`, `--reparse` | — | one-shot ingest, no server |

An agent home is any directory holding `{agent}/sessions/{encoded-cwd}/*.jsonl`,
so a third agent is one more `--extra-agent` flag; its basename becomes the root
label in every table. `--no-default-agents` scans only what you pass in.

```bash
pi-stats --extra-agent ~/work/.pi --extra-agent /srv/logs/team-agent --no-default-agents
```

Browser-side defaults (palette, grain, table sizes, notes, timestamp zone) live in
the settings modal and persist in `localStorage` only; each metric card's starting
chart type comes from the card spec instead — a calendar for volume, a split by
whoever produced the number for cost, tools and turns.

## Nix outputs

| target | what |
| --- | --- |
| `packages.default` | `pi-stats` — the API plus the compiled Astro bundle |
| `packages.frontend` | Astro build (`buildNpmPackage`, locked by `npmDepsHash`) |
| `packages.backend` | Python package with the test suite as `checkPhase` |
| `packages.gui` | `pi-stats-gui` — serve, print the URL, open an app window (`nix run .#gui`) |
| `packages.dockerImage` | `ghcr.io/c10udburst/pi-stats:<version>`, runs as uid 65534 |
| `devShells.default` | Python env + `nodejs_22`, `PYTHONPATH=backend` |
| `checks.*` | frontend build, backend build+tests, standalone pytest, CLI smoke test |
| `overlays.default` | `pi-stats`, `pi-stats-backend`, `pi-stats-frontend` in any pkgs |
| `nixosModules.default` | `services.pi-stats` — systemd unit, state directory, firewall option |

```nix
# flake.nix of some other host
inputs.pi-stats.url = "github:C10udburst/pi-dashboard";
imports = [ inputs.pi-stats.nixosModules.default ];
services.pi-stats = {
  enable = true;
  roots = [ "/home/alice/.pi" "/home/alice/.omp" ];
  settings = { host = "127.0.0.1"; port = 8080; pollInterval = 45; };
};
```

## Layout

```
gui.py             quick launcher: build, serve, print the URL, open an app window
backend/pi_stats/
  discovery.py   find {root}/{agent}/sessions/{encoded-path}/*.jsonl, decode the path
  parser.py      one file → session, events, context replay, price samples (resumable fold)
  pricing.py     price/metadata lookup: exact id > longest glob > variants
  price_sources.py  LiteLLM + OpenRouter fetch and parse (per-token → per-Mtok)
  model_registry.py  models.json → context windows, gateway labels, declared costs
  sync.py        incremental ingest (mtime+size, resumed from a checkpoint),
                 price learning, one re-parse pass
  query.py       metric registry, timeseries, dimension tables, composition, filters
  server.py      FastAPI app: /api/* and the static bundle on the same origin
  scheduler.py   APScheduler when present, a plain thread otherwise
  gui.py         launcher behind `pi-stats-gui` (browser discovery, bundle build)
frontend/src/
  layouts/App.astro        HTML shell + chrome islands
  components/**.tsx        Preact islands (filters, charts, tables, context, pricing, settings)
  hooks/                   useFilters, useApi (abortable), usePrefs, useFacets
  lib/                     api client, filter store, prefs, theme palettes, chart options
```

The dashboard is a set of Preact islands over a server-rendered shell: the
filter bar, KPI strip, each chart card and each table fetch independently, and
every request is keyed on the current filters plus the sync revision, so an
ingest refreshes the page without a reload.

Preact does not diff props while hydrating, so an attribute the server could not
know — the stored date range, the grain, a facet badge — would keep its
server-rendered value for good. `usePainted` defers exactly those attributes to
the pass after mount, which is what lets a range saved as `90d` light up `90d`.

## Licences

MIT for this code. Model price data comes from the
[LiteLLM model price list](https://github.com/BerriAI/litellm) and
[OpenRouter](https://openrouter.ai/models), each under their own terms.
