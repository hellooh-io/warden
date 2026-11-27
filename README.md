# warden

[![CI](https://github.com/chris-asmussen/warden/actions/workflows/ci.yml/badge.svg)](https://github.com/chris-asmussen/warden/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)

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
| `warden list` | Prints the registry as JSON. It shows the MCP servers, the skill directories, the migration ids, the workflows and the hidden-skill count, the skills-only plugins, and the managed hooks for each plugin. |
| `warden migrate [--all] [--mcp ...] [--plugins ...] [--skills ...] [--apply] [--home <dir>]` | Moves MCP servers and Skills out of Claude Code. This is a dry run. Add `--apply` to make the changes. Add `--home <dir>` to use a different Claude home for a test. A plugin moves fully only when warden carries everything it ships; refer to [Migration from Claude Code](#migration-from-claude-code). |
| `warden migrate --plugins <key...> --skills-only [--apply]` | Registers the plugins' skills in warden and keeps the plugins enabled. This does not cut Claude Code's own context: it gives warden's `search` and workflow hiding over those skills, and the plugins' commands, agents and other entry points keep working. |
| `warden up [--check]` | Makes each agent match the repo's `.warden/`: installs, settings, hooks, MCP servers, skills and the `/` menu. `--check` changes nothing and exits 1 when something would change. Refer to [A repo's environment](#a-repos-environment-warden). |
| `warden allow [--codex]` | Approves the repo's `.warden/` as it is now, so `warden up` may install and run what it declares. `--codex` also trusts the project in Codex, which Codex needs before it reads `.codex/`. |
| `warden codex manage\|unmanage <name@source...>` | Hands a plugin Codex enables itself to warden: off in Codex, and linked into each repo that declares it (Codex has no per-project plugin switch). `unmanage` turns it back on in Codex. |
| `warden lock` | Records what each of the repo's plugins resolved to in `.warden/warden.lock`. |
| `warden down` | Takes out everything `warden up` wrote for this repo. |
| `warden add --plugin <name@source> [--state native\|warden\|off] [--group required\|suggested]` | Declares a plugin in the repo's `.warden/warden.toml`. |
| `warden status` | Prints JSON: every plugin, skill and MCP server, and where each one is exposed (`native`, `warden`, `hidden`, `off`), with the migration that moved it. The editor mod reads this. Refer to [The Claude Code mod](#the-claude-code-mod). |
| `warden hide <name...>` / `warden unhide <name...>` | Keeps skills out of `search` and `route`, or shows them again. A hidden skill still loads by name with `use_skill`. A name is a bare skill name or `plugin:name`. |
| `warden menu show\|hide\|reset <name...>` | Whether skills show in Claude Code's `/` menu, applied by the warden mod. A workflow's step hides by default; `reset` goes back to that default. |
| `warden workflow suggest` | Prints JSON: the workflows your skills imply (a skill whose SKILL.md names other skills, native ones included), by `plugin:name`, leaving out ones already set. |
| `warden workflow set <name> <child...>` / `warden workflow remove <name>` | Sets a workflow's child skills, or removes the workflow. The children are hidden from `search` and `route` and still load by name. Refer to [Workflows and hidden internals](#workflows-and-hidden-internals). |
| `warden import [--home <dir>]` | An interactive wizard: it moves plugins and personal skills in (one migration run), suggests workflow groups, then offers cleanup. It writes nothing before you confirm. |
| `warden cleanup [--apply] [--yes] [--keep N] [--home <dir>]` | Reports stale entries, duplicates, native leftovers and old backups (a dry run). `--apply` asks once per group; `--yes` does not ask. `--keep N` (default 5) keeps the N newest migrations restorable. |
| `warden restore --id <migration-id> [--home <dir>]` | Reverses a migration. It puts back the changes in Claude. Add `--home <dir>` for a test home. |
| `warden routing show` | Prints the routing configuration as JSON. |
| `warden routing set-mode <auto\|ask>` | Sets the default routing mode. |
| `warden routing assist <on\|off>` | Beta, off by default. Turns assisted picking on or off: with it on, `route` ranks through the decision engine. With it off, `route` uses the lexical scorer and never loads an engine. Refer to [Choosing a decision engine](#choosing-a-decision-engine). |
| `warden routing prefer <name...>` | Adds names to `priority_order`. |
| `warden routing exclude <name...>` | Adds names to `exclude`. |
| `warden routing describe <name> <text>` / `warden routing describe <name> --clear` | Sets or removes a routing-only description override. |
| `warden routing add-rule --ext <e...> \| --glob <g> [--prefer <n...>] [--exclude <n...>]` | Adds a per-file routing rule. |
| `warden engine list` | Prints each decision engine, whether it can run here (and why not, including a bad option), and why you would select it. It checks packages and weight files without loading a model. Refer to [Choosing a decision engine](#choosing-a-decision-engine). |
| `warden engine use <name> [--tie-window <f>] [--top-k <n>] [--option <key>=<value> ...]` | Writes `routing.engine` after the engine loads and accepts its options. `<name>` is a built-in engine or `module:attr`. The same engine's stored settings are kept when they still validate; otherwise they are dropped, and the dropped keys are named. |
| `warden engine download [<name>]` | Fetches an engine's weights (default `model2vec`): the configured `model`/`revision` when that engine is configured with them, else its pin. It prints the path to stderr. |
| `warden engine eval [--engine <name>]` | Runs the route eval set through `fuzzy` (always the baseline column) and each available engine, a configured `module:attr` engine included. An engine whose results carry a `delegate` instruction is skipped with a note, since your agent makes its pick. It needs a source checkout. It exits 1 when model2vec misses a shovel case (the others are report-only), and 2 when it cannot run (no engine beside fuzzy available, an unknown or unavailable engine, or not a source checkout). |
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

- `list` — returns `{mcp_servers, skill_dirs, migrations, auto_start,
  workflows, skills_only_plugins}`.
- `register_mcp` — `params: {name, command, args?, env?}`.
- `register_skill` — `params: {path}`.
- `unregister` — `params: {kind: "mcp"|"skill", name}`.
- `migrate` — `params: {targets: {mcp, plugins, personal_skills,
  plugins_skills_only?}, apply?}`. This is a dry run and returns the plan. Set
  `apply` to true to make the changes. Each target is an array of names or
  keys, or the text `"all"`. `plugins_skills_only` registers those plugins'
  skills and keeps the plugins enabled.
- `restore` — `params: {id}`.
- `get_routing` — returns the routing configuration.
- `set_routing` — `params: {mode?, assist?, priority_order?, exclude?, rules?,
  descriptions?, engine?}`. It changes the routing configuration. Each given
  key replaces the stored one, except `engine`, which merges onto the stored
  block when it names the same engine (or none) and that block still
  validates (the result lists any stored keys it dropped as `dropped`); a
  `null` value inside `engine` clears that key, and `engine: null` goes back to
  `fuzzy`. A new engine block is checked against the engine before it is
  written. It takes built-in engine names only (see [SECURITY.md](SECURITY.md)).
  Pass `descriptions: {}` to remove every override. Refer to
  [Routing](#routing).
- `set_auto_start` — `params: {name, enabled?}`. It marks a Skill to load at
  every session start, or it removes the mark. Refer to
  [Always-on Skills](#always-on-skills-auto_start).
- `set_workflows` — `params: {workflows}`. It replaces the whole workflows
  block after it validates it (a cycle is rejected). `search` and `route` read
  the block on every call, so it applies at once. Refer to
  [Workflows and hidden internals](#workflows-and-hidden-internals).

There is no `cleanup` action: cleanup deletes files and edits Claude settings,
so it stays in the CLI.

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
Skill has none). When the configured decision engine falls back, the result
also has a top-level `reason`. `chosen` is `null` when nothing matches, and in
`ask` mode when there is more than one candidate. An engine that abstains can also return
`null` with candidates (laya does, when its calibrated `route` is `review`). Then
pick one of the candidates, if any, or call `search`. The `delegate` engine
always returns `null` with candidates (each with its `description`) and a
top-level `delegate` instruction: give the task and the candidates to a small,
cheap subagent and call the tool it picks. Refer to
[Choosing a decision engine](#choosing-a-decision-engine).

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
  description is long or overlaps with another tool's. It applies to every
  decision engine. When both the bare and the qualified name are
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

### Choosing a decision engine

**Assisted picking is a beta, and it is off by default.** With it off, `route`
ranks with `fuzzy`, the lexical scorer, and never loads an engine, whatever
`routing.engine` says. Turn it on with one key, `routing.assist`, or with the
CLI (`admin` `set_routing` takes `assist` too):

```bash
warden routing assist on         # off again: warden routing assist off
```

The decision engine is the part of `route` that ranks the catalog for a task
while assisted picking is on. warden has four built in, and you can add your
own. Set one with a single config key, `routing.engine`, or with the CLI.

model2vec is the recommended default. Install it and fetch its weights, and
with assisted picking on, `route` uses it with no other config:

```bash
pip install 'warden[semantic]'
warden engine download model2vec
warden engine list               # each engine, whether it can run here, which is default and active
```

With assisted picking on and no `routing.engine`, `route` uses model2vec when it can run. Without the
extra or the weights it uses `fuzzy` silently, with no fallback reason or
warning, so a bare install routes exactly as before engines existed. Set
`routing.engine` (for example `warden engine use fuzzy` to force word overlap)
to choose another engine; an engine you name explicitly reports its fallback.

Every engine gets the same treatment from routing. `exclude` and
`descriptions` apply before the engine sees the catalog. The engine only
ranks. Then routing applies `priority_order`, rule `prefer` and the fallback
the same way for every engine except `fuzzy`, which keeps its own additive
boosts (see [Routing](#routing)).

**Measured accuracy.** `warden engine eval` runs two locked catalogs of 8 cases
each, under their locked routing config. These are the numbers each engine got:

| engine | shovels | web search |
| --- | --- | --- |
| `fuzzy` | 3/8 | 2/8 |
| `model2vec` (`potion-base-32M`) | 8/8 | 5/8 |
| `laya` (experimental, not recommended) | 4/8 (4 abstain) | 0/8 (7 abstain) |

An abstain is not a pass. `delegate` has no number: the pick is made by your
agent's subagent, not by warden, so the eval skips it.

#### fuzzy (without model2vec)

This is what you get with assisted picking off (the default), when model2vec is
not installed, and what `warden engine use fuzzy` forces. Select it when your tasks use the same words as your tool
descriptions, or when you want nothing extra installed. It scores word overlap between the task
and each tool's name, description and argument names.

- Costs: nothing to install, no weights, about a millisecond per route.
- Needs: nothing.
- Avoid it when tasks are phrased in everyday words that the descriptions do not
  use. "putting in some tulip bulbs" shares no words with a gardening trowel, so
  fuzzy finds nothing.

#### model2vec (the recommended default)

Select it when fuzzy misses tasks that mean the same thing in other words. It
embeds the task and each tool with static embeddings and ranks by similarity,
in the warden process, on CPU.

```bash
pip install -e ".[semantic]"           # from a source checkout
warden engine download model2vec       # fetches the pinned weights, prints the path to stderr
```

No `warden engine use` is needed: with assisted picking on and no
`routing.engine`, it is the default.

- Costs: about 130 MB of weights (`minishlab/potion-base-32M` at
  `1e5a03f8eeb2c98b928fbbd846f22f816360919f`). The `semantic` extra adds
  model2vec, numpy, huggingface-hub, tokenizers, safetensors, hf-xet, filelock,
  fsspec, packaging, PyYAML, tqdm, Jinja2, MarkupSafe, joblib and cloudpickle.
  The first route loads the model (about 0.2 s); after that a route takes well
  under a millisecond.
- Needs: the downloaded weights. Options: `model` and `revision`, set together
  or not at all. `warden engine download model2vec` fetches the configured
  `model`/`revision` when they are set, else the default pin.
- Avoid it when your tool descriptions are long and overlap. The web search
  tools keep the top scores within a few hundredths, and three of 8 web cases
  pick the wrong tool:
  - "summarize the article at this link" picks TinyFish `fetch_content`, not
    Keenable `fetch_page_content`.
  - "read this React single-page app" picks `run_web_automation`, not
    `fetch_content`.
  - "cited multi-source report" picks Keenable `search_web_pages`, not
    `run_deep_research`.

  Static embeddings also ignore word order and negation. A low score does not
  mean a wrong pick, so model2vec never abstains.

#### laya (experimental, not recommended)

laya is experimental: it got 4/8 on shovels and 0/8 on web search. Select it
only to try a calibrated model that would rather abstain than guess;
`warden engine use laya` says so on stderr.
It runs laya's default engine since laya 0.5.0, vega: the `nandakishorm/vega-U`
engine at `22303fad` (66 MB) reading through the frozen `Qwen/Qwen3.5-0.8B` at
`2fc06364` (1.77 GB).

```bash
pip install 'warden[laya]'
warden engine download laya
warden engine use laya
```

- Costs: about 1.84 GB of weights plus torch. The first route loads the model
  (about 2 s on the Mac that ran the eval); after that a route takes tens of
  milliseconds.
- Needs: both pinned snapshots in the local cache. Only the download writes
  the reader link, `<hub cache>/warden-vega/<revision>/Qwen3.5-0.8B` (the name
  vega checks); `route` and `engine list` only check it, so a read-only cache
  works, and a missing or stale link reads as "run: warden engine download
  laya". Options: `model` and `revision`, as for model2vec; the download takes
  the configured engine pin, and the reader stays pinned. On Windows without
  symlink rights (no developer mode), the download makes a directory junction
  instead.
- Memory: the loaded model takes about 5 GB. When `route` switches to another
  engine, warden drops laya and frees it.
- How it decides: vega answers one choice question over up to 8 candidates
  (the fuzzy top 5 and the model2vec top 5), and warden routes on its
  calibrated `route`. When that is `review` (vega abstains at laya's default
  10% risk, or its conformal set holds more than one option), `chosen` is
  `null` and the last reason says why, for example `laya review: abstain (p
  0.35), ambiguous prediction_set of 3`.
- Avoid it in most setups. Measured with laya 0.5.4 and no prompt tuning, it
  got shovels 4 right and 4 abstains, and web search 0 right, 7 abstains and 1
  wrong pick: `keenable/fetch_page_content` at p 0.79 for "log into the vendor
  portal and download last month invoice". `warden[laya]` also pulls in
  `vegaml` (Apache-2.0), laya's engine. Its `learn` component now lives in the
  separate `vegaml-learn` package under PolyForm Noncommercial 1.0.0, which
  `warden[laya]` does not install.

#### delegate (your agent picks)

Select it when your agent can run a small, cheap subagent and you want a model
to make the pick without running one in warden. warden returns the fuzzy top
hits merged with the model2vec top hits (when model2vec is available), then the
rest of the catalog in catalog order, cut at `top_k`.
Each candidate carries its routing `description`, and its reason says `ranked
by fuzzy+model2vec`, `ranked by fuzzy` or `unranked (catalog order)`; the
`score` only reflects that order.

- Costs: nothing in warden. Each route costs your agent one subagent call.
- Needs: an agent that can start a subagent. Install `warden[semantic]` and
  download its weights too if you want model2vec to rank the list.
- Avoid it when you want `route` to answer by itself, when an extra model call
  per route is too slow or too costly, or when 20 descriptions make the
  subagent's prompt too long (lower `top_k`).

#### Configuration

```json
"engine": {"name": "model2vec", "tie_window": 0.05, "top_k": 5}
```

- `name` — `fuzzy`, `model2vec`, `laya`, `delegate`, or `module:attr` for your
  own engine (see below).
- `tie_window` — a number in [0, 1], default 0.05. See the tie-break below.
- `top_k` — an integer from 1 to 100, default 5, or 20 for any engine that
  returns a `delegate` instruction. An engine's results never hold more
  candidates than this. There is no score floor: correct picks can score as low
  as 0.014.
- Any other key is the engine's own option. An engine rejects keys it does not
  know, and `warden engine use` reports that before it writes.

Defaults apply when `route` runs; they are never written to the config.
`tie_window` and `top_k` do not apply to `fuzzy`, and an engine whose order is
its own decision (laya, delegate) skips the tie window; delegate rejects
`tie_window`. For the other engines, each candidate's `score` is the engine's raw score, rounded to 4 places, and
its `reasons` start with the configured engine name and the score, for example
`model2vec 0.71`, `laya 0.79` or `my_engine:WordMatch 1.00`.

**Tie-break.** Configuration decides only near-ties: candidates within
`tie_window` of the top raw score. A context-matched rule `prefer` wins anywhere
in the window. `priority_order` reorders a near-tie only when the raw top is
itself in `priority_order`; then the earliest listed entry in the window wins.
Outside the window the raw top always wins. Preferences never add to a score, so
a clear winner always stands. The winner's reasons add, for example,
`preferred within tie window 0.05 (priority_order #1)`.

**Fallback.** `route()` reads weights only from the local Hugging Face cache
(`warden engine download` fills it), and never uses the network. When the
configured engine cannot run (the extra is missing, the weights are missing or
incomplete, a `module:attr` does not import, its options do not validate, or
the engine raises, `SystemExit` included), `route()` uses `fuzzy`. It adds `engine <name> unavailable:
<why>; fuzzy fallback` to the candidate reasons and as the top-level `reason`
(so it shows even with no candidates); a model that fails to load names the fix
(`run: warden engine download <name>`). It prints a warning to stderr once per
engine and kind of failure. It never raises to the caller, and anything an
engine prints goes to stderr, never stdout (the MCP transport).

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

model2vec went from 5/8 to 8/8, and fuzzy from 2/8 to 4/8. The overrides were
written with the eval cases in view, so treat this as an upper bound on what
short descriptions can do, not as a held-out result.

#### Build your own

An engine is any object with these, and `warden engine` and `route` find it by
a `module:attr` name:

- `summary` — one line: why someone would select it.
- `validate(options)` — check the engine's own config keys and return them;
  raise `ValueError` on one it does not know. `options` is the `routing.engine`
  block without `name`, `tie_window` and `top_k`.
- `available(options)` — return `(ok, why)`: offline, cheap (check that files
  are there; load models in `rank`), and never raising.
- `rank(task, entries, options)` — return a `Decision`: a list of `(score,
  entry)` pairs, best first. It can also carry `abstain` (a reason to return
  `chosen: null`), `decided` (the order is final: skip the tie window),
  `delegate` (an instruction for the agent) and `reasons` (one reason per pair,
  shown in place of `<engine> <score>`).

Optional: `download(options)`, which `warden engine download` calls to fetch
weights, and `close()`, which `route` calls once when it switches to another
engine, to free a loaded model.

Import optional dependencies inside the methods; failures fall back as above.
warden reloads a `module:attr` engine when its source file changes. It is code
that warden imports and runs from your configuration: use only a module you
trust (see [SECURITY.md](SECURITY.md)).

This one counts the task's words that appear in each description:

```python
# my_engine.py
from warden.engines import Decision


class WordMatch:
    summary = "Counts the task's words that appear in each description."

    def validate(self, options):
        if options:
            raise ValueError(f"unknown key(s): {', '.join(sorted(options))}")
        return options

    def available(self, options):
        return True, "ok"

    def rank(self, task, entries, options):
        words = set(task.lower().split())
        scored = [(float(len(words & set(e.get("description", "").lower().split()))), e) for e in entries]
        return Decision(sorted(scored, key=lambda p: p[0], reverse=True))
```

Put `my_engine.py` where the warden process can import it (installed, or on
its `PYTHONPATH`), then point the config at the class. warden calls it with no
arguments to make the engine:

```bash
warden engine use my_engine:WordMatch
warden routing assist on       # the beta switch: route() uses no engine while it is off
```

```json
"engine": {"name": "my_engine:WordMatch"}
```

`warden engine list` and `warden engine eval` then include it. An engine that
lists the same entry twice keeps only the first.

## Workflows and hidden internals

A workflow is a skill whose instructions load other skills as its steps. List
the steps in the registry, and `search` and `route` show only the workflow:

```json
{ "workflows": { "deploy": ["build", "ship"], "ship": ["notify"] } }
```

```bash
warden workflow set deploy build ship
warden workflow set ship notify
warden workflow remove ship         # notify shows again
```

- A skill listed as any workflow's child is hidden. Workflows nest: here
  `ship` is hidden, and so is `notify` under it. Only `deploy` shows.
- Hidden is not removed. `use_skill` loads a hidden step by name, so the
  workflow still runs when its instructions say "now load `build`". When you
  load a workflow, `use_skill` appends its direct steps and the first sentence
  of each description, one level per load.
- Names are skill names, as `search` reports them. `plugin:name` picks one
  plugin's skill when two share a name; a bare name with several matches hides
  the first (the one `use_skill` loads) and warns. MCP tools are never hidden.
- This is not `routing.exclude`. `exclude` means "never pick in `route`" and
  leaves `search` alone; a workflow child is gone from both and still loads.
- A cycle is rejected when you set the block. If a hand edit leaves a bad
  block, warden warns and hides nothing, and `warden workflow remove` still
  works on it.

A single skill can be hidden without a workflow: `warden hide <name>` adds it to
the registry's `hidden` list, with the same effect (out of `search` and `route`,
still loaded by `use_skill`). `warden unhide <name>` takes it off the list.

## The Claude Code mod

Install it, and the `warden` command it runs:

```bash
pip install git+https://github.com/hellooh-io/warden
claude plugin marketplace add hellooh-io/warden
claude plugin install warden@warden
```

`plugin/` is a Claude Code mod (a plugin with a hooks module). It shows every
plugin, skill and MCP server on the machine, and moves each one between three
places:

- **Native**: Claude Code loads it in every session.
- **Warden**: behind warden, found with `search` and `route`.
- **Hidden**: behind warden, out of `search` and `route`; `use_skill` still loads it.

The pane uses the desktop app's native controls: buttons for the Plugins,
Skills and MCP servers tabs, and one picker per row. A plugin picks Off (which
runs `claude plugin disable`), Native or Warden. A skill picks Native, Warden or
Hidden. A plugin's skill moves with its plugin: picking Warden or Hidden for a
native plugin's skill moves the whole plugin behind warden (and hides that one
skill), and picking Native moves the whole plugin back. An MCP server picks Native or Warden.
A warden skill also picks On demand or At session start (auto-start).

Workflows have no tab for now: `warden workflow set <workflow> <steps...>` and
`warden workflow kind <workflow> router|sequence` write them, and `warden workflow suggest`
lists the ones your skills imply.

A step stays native, so nothing breaks, but the mod keeps it out of the skill
listing the model reads (a `prompt.attachment` hook on `skill_listing`), which is
what saves context. When the workflow itself loads (`/team:scoping`, say), a
`skill.prompt` hook appends its steps with their descriptions and tells Claude
to load each by name with the Skill tool, so the workflow runs as before.

**Skills** tab: one switch per skill, whether it shows in the `/` menu. warden
writes `user-invocable: false` (with a `# warden` marker) into a hidden skill's
SKILL.md, which Claude Code honours while still letting Claude load the skill,
and removes only its own line when the skill shows again. Plugin updates rewrite
those files, so the mod reapplies it at each session start (`warden menu
apply`); a `command.describe` hook also hides them meanwhile. A workflow's step is hidden by default; any skill can
be set either way (`warden menu show|hide|reset <plugin:name>`).

Native to Warden runs `warden migrate ... --apply` for that one item, Warden to
Native runs `warden restore` on the migration that moved it, and Warden and
Hidden switch with `warden hide` and `warden unhide`. A plugin's skills move
with the plugin. A warden skill also has an Auto switch (`warden auto-start`).
Plugin and MCP moves apply after `/reload-plugins` or a restart.

Load it with `claude --plugin-dir plugin`, then run `/warden` to open the pane.
Two options, set in `/config` under the plugin or under `pluginConfigs.warden`
in your settings: `command`, how to run the CLI (default `warden`; for a source
checkout, `python3 -m warden`), and `pythonPath`, the `PYTHONPATH` for that
command (the checkout's path, for a source checkout).

### The integration contract

warden works two ways: its own `/warden` pane, and as functionality another
mod builds into its own app. For the second, the mod adds a `$.warden` noun to
every mod's `$`, typed in `plugin/types/index.d.ts`. A host mod (for example, a
settings pane with tabs) draws warden's data in its own style, in its own tab,
and calls warden for every change; warden never draws inside the host:

| Method | Does |
| --- | --- |
| `$.warden.status({ refresh? })` | The `warden status` listing (cached until a change), or `{ error }` when the CLI did not run. |
| `$.warden.move({ kind, name, to })` | Moves one item to `native`, `warden` or `hidden`; answers `{ ok, message }`. |
| `$.warden.autoStart({ ref, on })` | Turns auto-start on or off for a warden skill. |
| `$.warden.menu({ ref, show })` | Shows a skill in the `/` menu, hides it, or (`null`) goes back to the default. |
| `$.warden.up({ allow?, check? })` | Runs `warden up` in the session's repo. Answers `needsAllow` and the `plan` when the repo's `.warden/` must be approved first; call again with `allow: true` once the person has read it. |
| `$.warden.add({ plugin, state?, group? })` | Declares a plugin in the repo's `.warden/` (a + button), then runs `up`. |

In a repo with a `.warden/`, each listed item also carries `source` (`repo` or
`personal`), `group` (`required`, `suggested` or `other`) and `agents`, and
each skill a `visibility` (`listed`, `on-demand` or `hidden`). A host shows
no Off or Warden move for a `required` item; `move` refuses one.

A host follows four rules:

1. Do not list `warden` under `dependencies`, so the host still loads where
   warden is not installed. Where it is not loaded, `$.warden` is absent and a
   call on it throws, and reading `$.warden` as a value fails
   `claude plugin validate`. So always call through a catch, and show the tab
   only when the listing is not null:
   `const status = await Promise.resolve().then(() => $.warden.status({})).catch(() => null)`.
   For the types, declare the slice of `Warden` the host calls on
   `EngineInterface` in its own module.
2. Read the listing that way while drawing the tab. It is cached, and every
   plugin's `$.warden` shares the cache, so a redraw runs nothing.
3. Call `move` and `autoStart` from the host's own button handlers (a button
   belongs to the plugin that draws it), show the `message`, then change one of
   the host's own state values so the tab draws again.
4. Draw the three places in the order Native, Warden, Hidden. Offer Hidden only
   for a skill already behind warden, and for a plugin's skill only Warden and
   Hidden (it moves to native with its plugin), as the warden pane does. A host
   that must keep some plugins on (its own, say) shows only Native for those.
5. Moving an item back to native restores the migration that moved it, which
   also brings back everything else in that run (`warden import` moves many at
   once); `move` names them in its message.

## A repo's environment (`.warden/`)

A repo declares the skills, plugins and MCP servers it works with in a
committed `.warden/` folder, and `warden up` sets up each agent to match, on
any machine. It works from the CLI alone; the mod adds the pane and live
changes on top.

```toml
# .warden/warden.toml
[marketplaces]
example-market = "owner/example-market"   # or [sources.<name>] type = "marketplace" | "git" | "path"

[plugins."alpha@example-market"]
group = "required"                        # required | suggested
state = "native"                          # native | warden | off

[skills."alpha:deploy"]
visibility = "on-demand"                  # listed | on-demand (loaded by name only) | hidden
menu = false                              # Claude Code's / menu

[mcp.search]
command = "search-server"
args = ["--stdio"]
visibility = "warden"                     # native | warden | off

[agents]
targets = ["claude-code", "codex"]        # default: every agent found on this machine

[agents."claude-code"]
hide_plugin_steps = true                  # see below; off by default
```

```toml
# .warden/workflows/scoping.toml: one file per workflow
skill = "alpha:scoping"   # defaults to the file name
runs = "one"              # one: a router; all: in order
steps = ["alpha:plan", "alpha:review"]
```

A workflow's steps are on demand: they leave the model's skill list and still
load by name. `.warden/warden.lock` (written by `warden lock`) records the
commit each plugin resolved to. Claude Code installs what its marketplace
serves, so the lock reports drift rather than pinning.

`warden up` asks first. Anything that installs or runs code (a marketplace, a
plugin, a hook, an MCP server command) waits for `warden allow`, which approves
the repo's path and a hash of those parts, so a change to them asks again.
Changing only visibility, menus or workflows never asks. Everything `up`
writes is recorded per repo in warden's config home, and `warden down` takes
exactly that back out. Nothing from a repo is saved into the personal registry.

What each agent gets:

| | Claude Code | Codex | Any MCP client |
| --- | --- | --- | --- |
| Plugins | `claude plugin install --scope local`; native and off in the repo's `.claude/settings.local.json` | A native plugin's skills linked into `.agents/skills`. A plugin Codex enables itself stays on everywhere until `warden codex manage` hands it over | Through warden's MCP server |
| MCP servers | The repo's local scope in `~/.claude.json` | A marked block in `.codex/config.toml` (read once the project is trusted in Codex: `warden allow --codex`) | Behind warden |
| Plugin hooks | A plugin behind warden: copied into the repo's `.claude/settings.local.json` | Copied into `.codex/hooks.json`, run once you approve them in Codex. An event Codex lacks is left out; tool matchers use Claude Code tool names | None |
| On demand | A native plugin's skill: the warden mod, or with `hide_plugin_steps` a marked `disable-model-invocation` line, served by warden's `use_skill`, and its workflow's SKILL.md names it. `skillOverrides` for project skills | Codex's `allow_implicit_invocation: false`, with a copied SKILL.md; a workflow's copy names its steps' files | Workflow steps stay out of `search`; `use_skill` on the workflow lists them |
| `/` menu | The skill's `user-invocable` line | None | None |

The SKILL.md lines (the `/` menu and on-demand ones) are in the shared plugin
cache, so they follow the repo a session starts in: a SessionStart hook in
the repo reapplies them, and a session elsewhere takes them out.

`hide_plugin_steps` is off by default because Claude Code reads the
on-demand line on every Skill call. While it is on, a session open in another
repo at the same time cannot load that step through the Skill tool, and has no
warden server to load it from. Turn it on where no other session uses those
plugins, or load the warden mod, which hides steps per session. Nothing is
marked unless warden's MCP server is registered, since a marked step loads
only through warden.

Files that hold this machine's paths are kept out of git through
`.git/info/exclude`.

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
  registry. warden disables the plugin in `~/.claude/settings.json`, and
  copies its hooks into your settings (see [Managed hooks](#managed-hooks)).
  Disabling a plugin turns off all of it, so warden moves a plugin fully only
  when it carries everything the plugin ships: its skills (the default
  `skills/` directory) and its hooks. A plugin with commands, agents, MCP or
  LSP servers, workflows, channels, a status line, output styles, themes,
  monitors, `bin/`,
  `userConfig`, dependencies, a plugin that another plugin depends on, a
  plugin a project's settings enable, or anything warden does not recognize is
  refused, and the dry run names why. Folders Claude Code never loads, such as
  `tests/`, `docs/` or `scripts/`, don't count. Move such a plugin with `--skills-only`,
  or keep it native. There is no `--force`.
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

`warden import` walks through the same choices interactively, and `warden
cleanup` keeps the registry and Claude Code in sync afterwards. Its report also
covers a registry check: skill directories that are gone, workflow and
auto_start names that no skill provides, plugin directories and hook roots to
repoint after a plugin update, duplicate skill names, personal skills still in
`~/.claude/skills`, and backups no migration needs.

### Managed hooks

A fully migrated plugin is disabled, and a disabled plugin's hooks stop. So
warden keeps the plugin's hooks in `hooks.json`, next to `config.json`, and
copies each one into `~/.claude/settings.json`. Claude Code runs the copies
natively, with its own matchers and rules.

- **What moves:** every hook of a fully migrated plugin, of any type.
- **What never moves:** hooks of skills-only or native plugins (they keep
  running from the plugin), and any entry you wrote yourself. warden removes
  only the exact copies it last wrote.
- **How copies are rewritten:** `${CLAUDE_PLUGIN_ROOT}` and
  `${CLAUDE_PLUGIN_DATA}` are filled in with the plugin's directory and its
  data directory (`~/.claude/plugins/data/<id>`), because settings hooks do not
  get them. A `command` hook also starts with `export CLAUDE_PLUGIN_ROOT=...
  CLAUDE_PLUGIN_DATA=...;`, so scripts that read the environment still work.
  On Windows only the path filling applies.
- **Restore** removes a run's copies. **Cleanup** repoints them after a plugin
  update.
- Claude Code runs identical handlers once across settings files. If you
  already have a handler identical to a copy in another settings file, it now
  runs once where it ran twice before.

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
   any, or call `search`. With assisted picking on (a beta you can turn
   on), `route` may return a `delegate` instruction: give the task and
   the candidates to a small, cheap subagent and call the tool it picks.
2. Or call `search` to find a capability by keyword.
3. Then call `call_tool` or `use_skill` on the result.
4. A workflow result may list hidden steps, and a Skill-tool name may be
   unavailable: load either by name with `use_skill`, don't search for it.
```

## Tests

```bash
python3 -m unittest discover -s tests -v
```

`tests.test_search` and `tests.test_config` are self-contained and need no other
software. `tests.test_integration` runs the full server through stdio MCP. It
uses a test MCP server and a test skill, and it needs `mcp`. If `mcp` is not
installed, this test skips automatically. The real-model engine tests need
the `semantic` (or `laya`) extra and the downloaded weights; without them they
skip.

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
