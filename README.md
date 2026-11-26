# warden

[![CI](https://github.com/chris-asmussen/warden/actions/workflows/ci.yml/badge.svg)](https://github.com/chris-asmussen/warden/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)

warden is one MCP server. It gives an agent access to many other MCP
servers and Skills. The agent sees only 5 tools:

- `search(query, limit=5)` — This tool does a regex or keyword search. It looks
  in the name, the description, and the arguments of each tool. It also looks in
  the name and the description of each Skill. No other data goes to the agent.
- `call_tool(server, name, arguments)` — This tool sends a call to the MCP
  server that has the tool. Use a `search` result to find the server and the
  tool.
- `use_skill(name)` — This tool returns the full instructions for a Skill. Use a
  `search` result to find the Skill.
- `admin(action, params)` — This tool controls the registry. It can also move
  MCP servers and Skills out of Claude Code. The changes are immediate, and you
  do not restart the server. Refer to [The `admin` tool](#the-admin-tool).
- `route(task, context=None, mode=None)` — This tool selects the best tool or
  Skill for a task. It ranks the candidates and returns the best one. It may
  return `chosen: null`; then pick one of the candidates, if any, or call
  `search`. It does not run the tool. Refer to [Routing](#routing).

At start, warden connects one time to each MCP server in the
configuration and gets its tools with `list_tools`. It also reads each Skill
directory and finds the `SKILL.md` files. warden keeps this catalog on the
server. The model does not get these definitions. The model gets only `search`
results, and only when it asks.

## How to use

The goal is to move your MCP servers and Skills behind warden. Then the
Claude context has only the 5 tools. warden supplies the other data only
when the agent asks for it.

1. **Install.**
   ```bash
   pip install -r requirements.txt        # or: pip install .  (for the warden command)
   ```

2. **Test first (the safe method).** The dry run shows each change. Then apply
   the migration to a temporary Claude home. warden does not change your
   real `~/.claude`.
   ```bash
   warden migrate --all                                   # dry run: shows each change
   warden migrate --all --apply --home /tmp/fake-claude   # apply to a temporary home
   warden restore --id <printed-id> --home /tmp/fake-claude
   ```

3. **Do the real migration.** Remove `--home` to change your real Claude
   configuration. warden adds the items to the registry. warden also
   disables the items in Claude.
   ```bash
   warden migrate --all --apply     # or select items: --plugins X --skills Y --mcp Z
   warden list                      # look at the registry
   ```
   To move only some items, add them one at a time. Use
   `warden add-mcp <name> --command <cmd> [--args ...]` or
   `warden add-skill <path>`.

4. **Set warden as the only MCP server in Claude.** Refer to the JSON in
   [Setup](#setup). Then restart Claude Code. Claude Code reads the disabled
   items at start. warden does not need a restart, because its catalog
   updates immediately.

5. **Tell the agent to use warden (one command).** warden does not start
   hidden skills automatically. Run `warden init`. It writes a short
   capability block into your agent-instruction file. The block tells the agent
   to call `route` or `search` first. The command asks for the scope and the
   file, and it does not change anything until you confirm.
   ```bash
   warden init                       # asks the scope and the file, then writes
   ```
   Refer to
   [Limitation](#limitation-warden-does-not-start-skills-automatically) for the
   full text and the manual method.

6. **Use warden.** Give Claude a usual instruction. When Claude needs a
   tool, it calls `route` or `search`. Then it calls `call_tool` or
   `use_skill`. To add or move more items later, an agent calls the `admin`
   tool, or you use the CLI. To reverse a migration, use
   `warden restore --id <id>`.

Each section below gives more data: [CLI](#cli),
[The `admin` tool](#the-admin-tool),
[Migration from Claude Code](#migration-from-claude-code).

## Setup

```bash
pip install -r requirements.txt
```

warden reads its catalog from a registry file. The registry file has the
same structure as `config.example.json`:

```json
{
  "mcp_servers": {
    "github": { "command": "npx", "args": ["-y", "@modelcontextprotocol/server-github"], "env": {} }
  },
  "skill_dirs": ["./skills"]
}
```

You do not have to write the registry manually. The commands
`warden add-mcp`, `add-skill`, and `migrate` make the registry and change
it. An empty registry is also correct. Then warden starts with an empty
catalog and prints one line to stderr. An agent can then fill the registry with
the `admin` tool.

### Config location

warden finds the registry in this sequence:

1. `WARDEN_CONFIG` — the full path to the `config.json` file.
2. `WARDEN_HOME` — a directory. The registry is `<home>/config.json`.
3. The default: `~/.config/warden/config.json` (XDG).

All writes go to `WARDEN_CONFIG`, `WARDEN_HOME`, or the XDG default.
The commands `add-mcp`, `add-skill`, `migrate`, and the `admin` tool make these
writes. The writes do not go to the current directory. Therefore the registry
stays available in all sessions and from all directories. For reads, if none of
these are present, warden uses `./warden.config.json`.

To start the server, use one of these commands:

```bash
python3 -m warden          # or: warden  (the installed console command)
```

Each command is the same as `warden serve`.

Set warden as the only MCP server in your MCP client. Example clients are
Claude Desktop, Claude Code, Copilot CLI, and Cursor. For example:

```json
{
  "mcpServers": {
    "warden": {
      "command": "python3",
      "args": ["-m", "warden"],
      "cwd": "/path/to/warden"
    }
  }
}
```

## CLI

The same registry operations are available to you as subcommands. The default
subcommand is `serve`.

| Command | Function |
| --- | --- |
| `warden serve` | Runs the MCP server. This is the default. |
| `warden init [--scope user\|project\|local] [--file CLAUDE.md\|AGENTS.md\|GEMINI.md] [--remove] [--print] [--yes]` | Writes the warden capability block into your agent-instruction file, so the agent calls `route` first. It asks for the scope and the file. Add `--yes` for a non-interactive run. |
| `warden add-mcp <name> --command <cmd> [--args ...] [--env K=V ...]` | Adds an MCP server to the registry. |
| `warden add-skill <path>` | Adds a Skill directory to the registry. warden reads its `SKILL.md` files. |
| `warden list` | Prints the registry as JSON. It shows the MCP servers, the skill directories, and the migration ids. |
| `warden migrate [--all] [--mcp ...] [--plugins ...] [--skills ...] [--apply] [--home <dir>]` | Moves MCP servers and Skills out of Claude Code. This is a dry run. Add `--apply` to make the changes. Add `--home <dir>` to use a different Claude home for a test. |
| `warden restore --id <migration-id> [--home <dir>]` | Reverses a migration. It puts back the changes in Claude. Add `--home <dir>` for a test home. |
| `warden routing show` | Prints the routing configuration as JSON. |
| `warden routing set-mode <auto\|ask>` | Sets the default routing mode. |
| `warden routing prefer <name...>` | Adds names to `priority_order`. |
| `warden routing exclude <name...>` | Adds names to `exclude`. |
| `warden routing describe <name> <text>` / `warden routing describe <name> --clear` | Sets or removes a routing-only description override. |
| `warden routing add-rule --ext <e...> \| --glob <g> [--prefer <n...>] [--exclude <n...>]` | Adds a per-file routing rule. |
| `warden routing semantic <on\|off> [--backend model2vec\|laya] [--tie-window <f>] [--top-k <n>]` | Turns semantic routing on or off. Other semantic settings are kept. Refer to [Semantic routing](#semantic-routing-optional). |
| `warden semantic download [--backend model2vec\|laya]` | Fetches the pinned model weights. It prints the path to stderr. |
| `warden semantic eval [--backend model2vec\|laya]` | Runs the route eval set through lexical and each available backend. It needs a source checkout. It exits 1 when model2vec misses a shovel case (laya is report-only), and 2 when it cannot run (no backend available, an unknown or unavailable backend, or not a source checkout). |
| `warden auto-start list` | Prints the Skills that load at every session start. |
| `warden auto-start add <name...>` | Marks Skills to load at every session start. Restart the client to apply. |
| `warden auto-start remove <name...>` | Stops the Skills from loading at every session start. |

```bash
warden add-mcp github --command npx --args -y @modelcontextprotocol/server-github
warden add-skill ~/my-skills
warden list
```

## The `admin` tool

The `admin(action, params)` tool gives the registry operations to an agent
through MCP. The agent can set up warden or change it, and the agent does
not restart the server. After each change, warden makes the internal
catalog again. Therefore `search` shows the change immediately. The actions are:

- `list` — returns `{mcp_servers, skill_dirs, migrations}`.
- `register_mcp` — `params: {name, command, args?, env?}`.
- `register_skill` — `params: {path}`.
- `unregister` — `params: {kind: "mcp"|"skill", name}`.
- `migrate` — `params: {targets: {mcp, plugins, personal_skills}, apply?}`. This
  is a dry run and returns the plan. Set `apply` to true to make the changes.
  Each target is an array of names or keys, or the text `"all"`.
- `restore` — `params: {id}`.
- `get_routing` — returns the routing configuration.
- `set_routing` — `params: {mode?, priority_order?, exclude?, rules?,
  descriptions?, semantic?}`. It changes the routing configuration. Each given
  key replaces the stored one, except `semantic`, which merges onto the stored
  block; a `null` value inside `semantic` clears that key. Pass
  `descriptions: {}` to remove every override. Refer to [Routing](#routing).
- `set_auto_start` — `params: {name, enabled?}`. It marks a Skill to load at
  every session start, or it removes the mark. Refer to
  [Always-on Skills](#always-on-skills-auto_start).

## Routing

The `route` tool selects the best tool or Skill for a task. It ranks the
candidates and returns the best one. It does not run the tool. The agent then
calls `call_tool` or `use_skill` on the result.

`route(task, context=None, mode=None)`:

- `task` — a description of what you want to do.
- `context` — optional and light. It is `{"file_path"?, "extension"?,
  "project_markers"?}`. It holds references only, not file content. If you omit
  it, warden still ranks from the configuration.
- `mode` — `"auto"` returns the single best pick. `"ask"` returns a ranked list.
  The default comes from the configuration. If only one tool is a candidate,
  warden returns it directly and does not rank.

The result is `{"mode", "single_option", "chosen", "candidates"}`. Each
candidate has a `name`, a `score`, and `reasons`, plus a `server` for a tool (a
Skill has none). When semantic routing is enabled but falls back, the result
also has a top-level `reason`. `chosen` is `null` when nothing matches, and in
`ask` mode when there is more than one candidate. A backend that abstains can also return
`null` with candidates (laya does, when its calibrated `route` is `review`). Then
pick one of the candidates, if any, or call `search`.

Routing rules live in the configuration (the `routing` block). warden reads
them at each call, so a change takes effect immediately.

- `priority_order` — a list of names. An earlier name gets a higher rank and
  wins a tie.
- `exclude` — a list of names. warden never routes to these.
- `rules` — per-file rules. Each rule is
  `{"when": {"extension"?: [...], "path_glob"?: "..."}, "prefer"?: [...],
  "exclude"?: [...]}`. A rule matches the passed `context`. If you omit the
  context, warden skips the context rules and uses `priority_order` and
  `exclude` only.
- `descriptions` — optional. An object that maps a name to a short
  replacement description, used for routing only. Use it when a downstream
  description is long or overlaps with another tool's. It applies to both the
  lexical and the semantic stage. When both the bare and the qualified name are
  set, the qualified one wins. `search` and the catalog are unchanged: `search`
  stays lexical over the original descriptions.

A name in `priority_order`, `exclude`, a rule's `prefer` or `exclude`, or a
`descriptions` key is a bare name (`search`) or a server-qualified name
(`tinyfish/search`). Use the qualified form when two servers have a tool with
the same name. A Skill has no server, so it matches on its bare name only. A
name that holds a `/` is read as `server/name`: `a/b` matches tool `b` on server
`a` (or a Skill named `a/b`), and a tool named `a/b` on server `x` is `x/a/b`.

**Changed from the last release:** a tool whose own name contains `/` must now
be referenced as `server/name` in `exclude`, `priority_order`, `rules` and
`descriptions`. A bare `a/b` no longer matches it; update such entries to
`x/a/b`.

Set the rules with the CLI or the `admin` `set_routing` action:

```bash
warden routing set-mode ask
warden routing prefer ts-tools code-reviewer
warden routing exclude legacy-linter
warden routing add-rule --ext tsx --prefer ts-tools
warden routing describe keenable/search_web_pages "Search the web for quick facts, prices, news and current events."
warden routing describe keenable/search_web_pages --clear
warden routing show
```

### Semantic routing (optional)

Lexical routing needs the task to share words with the tool description.
"putting in some tulip bulbs" shares no words with a gardening trowel, so the
lexical scorer finds nothing. The opt-in semantic stage ranks by embedding
similarity in the warden process instead. The base install stays `mcp` only.

```bash
pip install -e ".[semantic]"     # from a source checkout
warden semantic download         # fetches the pinned weights, prints the path to stderr
warden routing semantic on       # writes routing.semantic, prints the block
warden routing show
```

The `semantic` extra installs model2vec. Beyond what `mcp` already brings, it
adds numpy, huggingface-hub, tokenizers, safetensors, hf-xet, filelock, fsspec,
packaging, PyYAML, tqdm, Jinja2, MarkupSafe, joblib and cloudpickle.

The `routing.semantic` block:

```json
"semantic": {"enabled": true, "backend": "model2vec", "tie_window": 0.05, "top_k": 5}
```

- `enabled` — `false` behaves exactly like no `semantic` block.
- `backend` — `"model2vec"` (the default) or `"laya"` (see below).
- `model` and `revision` — optional, and set together or not at all. The default
  pin is `minishlab/potion-base-32M` at revision
  `1e5a03f8eeb2c98b928fbbd846f22f816360919f`. `warden semantic download` fetches
  only the default pin, so a custom model must already be in the Hugging Face
  cache.
- `tie_window` — a number in [0, 1], default 0.05. See the tie-break below.
- `top_k` — an integer from 1 to 20, default 5. Semantic results never hold more
  candidates than this. There is no score floor: correct picks can score as low
  as 0.014.

Each semantic candidate's `score` is the raw similarity, rounded to 4 places,
and its `reasons` read `semantic 0.71 (model2vec)`.

**Tie-break.** Configuration decides only near-ties: candidates within
`tie_window` of the top raw score. A context-matched rule `prefer` wins anywhere
in the window. `priority_order` reorders a near-tie only when the raw top is
itself in `priority_order`; then the earliest listed entry in the window wins.
Outside the window the raw top always wins. Preferences never add to a score, so
a clear semantic winner always stands. The winner's reasons add, for example,
`preferred within tie window 0.05 (priority_order #1)`. This applies to model2vec
only: laya's pick is its own calibrated decision, so `tie_window`, rule `prefer`,
and `priority_order` do not reorder it (`exclude` still removes candidates first).

**Fallback.** `route()` reads weights only from the local Hugging Face cache
(`warden semantic download` fills it). When semantic routing is enabled but cannot run (the
extra is missing, the weights are missing or incomplete, the backend is not in this build, or
the backend raises), `route()` uses the lexical path. It adds `semantic
unavailable: <why>; lexical fallback` to the candidate reasons and as the
top-level `reason` (so it shows even with no candidates), and prints a
warning to stderr once per reason. It never raises to the caller, and it never
writes to stdout.

**Measured accuracy.** `warden semantic eval` runs each catalog under its locked
routing config, so the lexical numbers are under that config too. Each catalog
has 8 cases. The eval exits 1 when model2vec misses a shovel case (laya is
report-only), and 2 when it cannot run.

| scorer | shovels | web search |
| --- | --- | --- |
| lexical | 3/8 | 2/8 |
| model2vec `potion-base-32M` | 8/8 | 5/8 |
| laya (vega engine, Qwen3.5-0.8B reader) | 4/8 (4 abstain) | 0/8 (7 abstain) |

The model2vec web misses:

- "summarize the article at this link" picks TinyFish `fetch_content`, not
  Keenable `fetch_page_content`.
- "read this React single-page app" picks `run_web_automation`, not
  `fetch_content`.
- "cited multi-source report" picks Keenable `search_web_pages`, not
  `run_deep_research`.

**Measured example: description overrides (not the eval).** The eval above
uses the locked config with no overrides. As a one-off check, the web catalog
was run under its locked config plus these `descriptions`:

```json
"descriptions": {
  "keenable/search_web_pages": "Search the web for quick facts, prices, news and current events.",
  "keenable/fetch_page_content": "Read and summarize the text of an article or static web page at a URL.",
  "tinyfish/search": "Search the web and return a list of result links.",
  "tinyfish/fetch_content": "Render and read JavaScript-heavy pages such as React single-page apps.",
  "tinyfish/run_deep_research": "Write a long cited report that researches a topic across many sources.",
  "tinyfish/run_web_automation": "Operate a website in a browser: log in, click, fill and submit forms, download files."
}
```

model2vec went from 5/8 to 8/8, and lexical from 2/8 to 4/8. The overrides were
written with the eval cases in view, so treat this as an upper bound on what
short descriptions can do, not as a held-out result.

**Limits.** Similarity is not understanding. Static embeddings ignore word order
and negation. Long, overlapping descriptions (the web search tools) keep the top
scores within a few hundredths, so the right tool can lose. A low score does not
mean a wrong pick, so model2vec never abstains.

**laya backend (opt-in, measured, not recommended).** Install it with
`pip install 'warden[laya]'`, then run `warden semantic download --backend laya`.
It runs laya's default engine since laya 0.5.0, vega: the `nandakishorm/vega-U`
engine at `22303fad` (66 MB) reading through the frozen `Qwen/Qwen3.5-0.8B` at
`2fc06364` (1.77 GB), about 1.84 GB plus torch. Both are pinned, and `route()`
loads them from the local cache only. The download also links the reader as
`<hub cache>/warden-vega/<revision>/Qwen3.5-0.8B`, the name vega checks. It asks
one choice question (`agent.predict`) over up to 8 candidates (the lexical top
5 and the model2vec top 5). Each option is the candidate's name and its first
sentence (vega cuts an option at 32 tokens), and the task alone is the state.
No fit or calibration runs on warden's side: the answer comes from the
checkpoint's shipped calibration. warden routes on vega's `route`, never on a
probability. `route` is `review` when vega abstains (the top probability is under
the threshold calibrated for a 10% error rate, laya's default risk) or when the
conformal `prediction_set` (alpha 0.10) holds more than one option. Then `chosen`
is `null`, the set members come first in `candidates`, and the last reason names
why, for example `laya review: abstain (p 0.35), ambiguous prediction_set of 3`.
vega's `unbound` (off-distribution) flag is added to that reason but never
routes, as laya's docs advise. The score is vega's probability, for display and
order only. Measured with laya 0.5.4 and no prompt tuning: shovels 4 right and 4
abstains, web search 0 right, 7 abstains and 1 wrong pick, against model2vec's
8/8 and 5/8. An abstain is not a pass. Its single wrong pick was
`keenable/fetch_page_content` at p 0.79 for "log into the vendor portal and download
last month invoice". model2vec remains the recommended backend. `warden[laya]`
also pulls in `vegaml` (Apache-2.0), laya's engine. Its `learn` component now
lives in the separate `vegaml-learn` package under PolyForm Noncommercial 1.0.0,
which `warden[laya]` does not install.

## Always-on Skills (auto_start)

Most Skills stay hidden until `search` surfaces them. This keeps the context
small. Some Skills only work when they are always active, though. A "think
before you code" ruleset, for example, must sit in the context before the agent
writes anything; it cannot wait for a search. `auto_start` is the opt-in for
that case.

A Skill flagged `auto_start` has its full text folded into warden's MCP server
instructions. The MCP client reads those instructions one time, at the start of
each session, so the Skill is always active. warden still stays one MCP server,
and your other Skills stay on demand.

```bash
warden add-skill ~/skills/ponytail   # register the skill dir first
warden auto-start add ponytail       # mark it always-on (by skill name)
warden auto-start list
warden auto-start remove ponytail
```

An agent can do the same with the `admin` `set_auto_start` action.

Keep this set small. Each always-on Skill spends context in every session, which
is the cost warden otherwise removes. Note these limits:

- **It needs a client restart.** The MCP client reads the instructions only at
  start. So a new or removed `auto_start` Skill takes effect at the next
  restart. The on-demand catalog still updates immediately.
- **The client must inject server instructions.** Claude Code does. Not every
  MCP client does.
- **warden caps the size.** If the always-on text gets too long, warden
  truncates it and prints a warning. Flag fewer Skills.

## Migration from Claude Code

Claude Code loads each MCP tool and Skill into the context at start. The
`migrate` command moves them behind warden. The command does these tasks:

- **MCP servers** — warden copies the server into the registry.
  warden removes the server from `~/.claude.json` (the user scope or the
  project scope).
- **Plugins** — warden adds the Skills directory of the plugin to the
  registry. warden disables the plugin in `~/.claude/settings.json`. This
  action disables all the functions of that plugin. Look at the dry run first.
- **Personal skills** — warden moves the directory
  `~/.claude/skills/<name>` into a warden directory. warden adds that
  directory to the registry.

Before each change, warden makes a backup of the file. warden also
writes a manifest that permits a reverse. Therefore `restore --id <id>` (or
`admin restore`) puts back all the changes.

```bash
warden migrate --all                 # dry run: shows each change
warden migrate --all --apply         # apply the changes and print the migration id
warden restore --id <id>             # reverse the migration
```

**Safe test.** By default, `migrate` and `restore` change your real `~/.claude`.
Add `--home <dir>` to use a different Claude home. Then you can do a full test of
a migration and its `restore`. Your real configuration does not change.

```bash
warden migrate --all --apply --home /tmp/fake-claude
warden restore --id <id> --home /tmp/fake-claude
```

> **Restart Claude Code.** Claude Code reads `~/.claude.json` and
> `~/.claude/settings.json` at start. Therefore the changes to the MCP servers
> and the plugins take effect only after a restart. The warden catalog
> updates immediately.

### Limitation: warden does not start skills automatically

You get skills behind warden only through `route` or `search`. Claude Code
cannot start these skills automatically from their description. This is the cost
to keep them out of the context until you need them. To help, tell the model to
use warden first.

For a Skill that must be active in every session (for example, a "think before
you code" ruleset), use [`auto_start`](#always-on-skills-auto_start). That is the
opt-in override to this limitation, for the few Skills that need it.

**The easy way.** Run `warden init`. It writes the capability block below into
your agent-instruction file (`CLAUDE.md`, `AGENTS.md`, or `GEMINI.md`). It asks
for the scope (user, project, or local) and for the file, and it writes only
after you confirm. A second run replaces the block in place. `warden init
--remove` strips it again. If you ran `warden init` before `route` could return
`chosen: null`, run it again to get the current block.

```bash
warden init                 # interactive: asks the scope and the file
warden init --print         # show the block without writing
warden init --remove        # remove the block
```

**The manual way.** Copy this text into your agent-instruction file:

```markdown
## Capabilities via warden

warden keeps many tools and Skills out of your context. Before you decide
that a capability is not available, use warden first:

1. Call `route` with a short description of the task. Add the current file
   path if you have one. `route` returns the best tool or Skill to use.
   It may return `chosen: null`. Then pick one of the candidates, if
   any, or call `search`. When `route` returns a `delegate`
   instruction, give the task and the candidates to a small, cheap
   subagent and call the tool it picks.
2. Or call `search` to find a capability by keyword.
3. Then call `call_tool` or `use_skill` on the result.
```

## Tests

```bash
python3 -m unittest discover -s tests -v
```

`tests.test_search` and `tests.test_config` are self-contained and need no other
software. `tests.test_integration` runs the full server through stdio MCP. It
uses a test MCP server and a test skill, and it needs `mcp`. If `mcp` is not
installed, this test skips automatically. The real-model semantic tests need
the `semantic` extra and the downloaded weights; without them they skip.

## Design notes

- The search is one function. It does regex scoring and keyword scoring
  together, and it uses only the standard `re` module. Refer to
  `warden/search.py`.
- The `call_tool` tool opens a new connection to the MCP server for each call.
  It does not keep a pool of connections. Refer to `warden/downstream.py`.
  This design is simple and correct. It is sufficient, unless the start time of
  the subprocess becomes a measured problem.
- The configuration is plain JSON. It does not need a YAML dependency for two
  keys.

## Support

If warden is useful to you, add a star to the repository. A star helps other
people find the project. It is optional. It is not a condition to use warden or
to contribute.
