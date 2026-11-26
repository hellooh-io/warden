# Roadmap

The main goal of warden is a small agent context. The agent must still get
access to many MCP servers and Skills when it needs them. Each item here serves
this goal. This document changes over time. Open an issue to propose a change.

## Shipped

- Unreleased — workflow visibility (plan: `plans/workflow-visibility.md`).
  Move only what warden will not break.
  - Workflows: a registry map from a wrapper skill to its children. `search`
    and `route` show only the wrapper. Hidden children still load by name.
  - Managed hooks: warden copies each migrated plugin's hooks into Claude
    Code settings, with the plugin paths filled in, so disabling a plugin keeps
    its hooks. Claude Code runs them as usual.
  - A plugin moves fully only if warden carries all of it (skills and hooks).
    Plugins with commands, agents, or other features move skills-only or stay
    native.
  - The `warden import` wizard: migrate per plugin, suggest workflow groups,
    then run cleanup.
  - The `warden cleanup` command: stale entries, duplicates, native leftovers,
    and old backups. Its report also covers the registry check planned for
    `warden doctor`.
- Unreleased — assisted picking is a beta you can turn on (`routing.assist`,
  `warden routing assist on|off`, or `admin` `set_routing`). It is off by
  default: `route` then ranks with `fuzzy`, the word-overlap scorer, and never
  loads an engine. With it on, `route` ranks through the decision engines below.
- Unreleased — swappable decision engines (beta, behind `routing.assist`). The
  part of `route` that ranks the catalog is a decision engine, set with one key,
  `routing.engine` (`warden engine list|use|download|eval`). Unset, it is
  model2vec when it can run, else `fuzzy` silently.
  - Done: the engine contract in `warden/engines` and custom engines by
    import path (`"name": "pkg.module:factory"`), with a README example that
    a test runs.
  - Done: the model2vec engine (`warden[semantic]`, `potion-base-32M`), the
    near-tie preference, and server-qualified names (`server/name`) in
    routing lists. Measured 8/8 shovels and 5/8 web search, against fuzzy's
    3/8 and 2/8.
  - Done, experimental and not recommended: the laya engine (`warden[laya]`) on laya's
    default vega engine (`vega-U` with the Qwen3.5-0.8B reader, about 1.84 GB
    plus torch, both pinned). It routes on vega's calibrated `route`: review,
    and so `chosen: null`, when it abstains at laya's default 10% risk or its
    conformal set (alpha 0.10) holds more than one option. `unbound` is
    reported, not routed on. Measured zero-shot, untuned: shovels 4/8 with 4
    abstains, web search 0/8 with 7 abstains and 1 wrong pick.
  - Done: the delegate engine. warden runs no model: `route` returns the fuzzy
    and model2vec candidates, padded in catalog order and each with its routing
    description, with `chosen: null` and a `delegate` instruction. The
    `warden init` block and the `route` tool description tell the agent to let
    a small, cheap subagent pick.
  - Done: per-tool description normalization (`routing.descriptions`, set
    with `warden routing describe` or `admin` `set_routing`). A measured
    example on the web catalog took model2vec from 5/8 to 8/8.
  - Changed: `routing.engine` replaces `routing.semantic` (a leftover
    `routing.semantic` key is ignored), candidate reasons start with the engine
    name (`model2vec 0.71`), and `warden engine`
    replaces `warden semantic download|eval` and `warden routing semantic
    on|off`. A routing name with `/` is read as `server/name`. A tool whose own
    name contains `/` must now be listed as `server/name` (`x/a/b`); a bare
    `a/b` no longer matches it. `route` adds a top-level `reason` when the
    configured engine falls back to fuzzy.
- 0.4.0 — opt-in `auto_start` for Skills. A Skill flagged `auto_start` has its
  full text folded into warden's MCP server instructions, so the client loads it
  at every session start. This supports a Skill that only works when it is always
  active. Set it with `warden auto-start` or the `admin` `set_auto_start` action.
- 0.3.0 — the `warden init` command. It writes a capability block into your
  agent-instruction file (`CLAUDE.md`, `AGENTS.md`, or `GEMINI.md`), so the
  agent calls `route` first. It asks for the scope (user, project, or local) and
  the file. It is idempotent, and `--remove` reverses it.
- 0.2.0 — the `route` tool and the routing configuration. `route` ranks the
  candidate tools and Skills for a task and returns the best one. It does not
  run the tool. The routing block adds `priority_order`, `exclude`, and per-file
  rules, with an `auto` mode and an `ask` mode.

## Now (0.2.x — make the current features strong)

- Add more tests for the edge cases in `migrate` and `restore`. Test a partial
  failure and its rollback. Test mixed selections. Test a second run for
  idempotency.
- Improve the relevance of `search`. The current score uses regex counts and
  substring counts. Look at simple improvements to the rank. Do not add a
  dependency.
- Add a short video or GIF of the migration to the README.

## Next (0.2 — usability)

- Workflow visibility v2, for MCP: per-server tool allowlists (block or hide
  the tools left off the list), MCP tools as workflow children, and MCP steps
  in `import` and `cleanup`.

- Add a `warden status` command. Give the `list` command more output.
- Improve the `migrate` output. Show a dry-run difference by plugin. Show each
  item that `--apply` disables.
- Add a `warden doctor` command that checks that the MCP servers respond. The
  registry check it planned is in the `warden cleanup` report.
- Reuse a connection in `call_tool` when a downstream server gets many calls.
  The current code opens one connection for each call.
- Add an opt-in auto-execute for `route`. Today `route` returns the pick and the
  agent runs it. A flag could make `route` run the chosen tool directly.
- Add project-local routing rules. Read a `./.warden.json` file so a project can
  set its own `priority_order`, `exclude`, and rules, next to the global
  configuration.

## Later (ideas, no schedule)

- Support the configuration layout of more MCP clients in `migrate`, not only
  Claude Code. Use the same adapter boundary as `claude_env`.
- Handle a name conflict when two downstream servers have a tool with the same
  name. Routing lists already accept `server/name`.
- Publish the package to PyPI. Give a one-line install.
- Decision engines considered, not built (each fits as an engine): an Ollama engine
  (local, out of process) for models such as nimble (Bespoke-Nimble-9B, 9.5 GB),
  clef (Cloudflare, 27B, 17 GB),
  pplx-decider-flash (Perplexity 4B, 4.6 GB+), d3 (3.1 GB+), and autotrust-jev
  (8 GB+); and laya's classic encoder checkpoints (`convaiinnovations/laya`,
  `laya-multilingual`) as smaller in-process options.

## Not in scope

- warden does not proxy the claude.ai integrations, for example Slack or
  Drive. These are not local stdio servers.
- warden keeps the model-facing tool set as small as possible. A new
  model-facing tool needs a strong reason. Prefer an `admin` action or a CLI
  subcommand instead. The tools today are `search`, `call_tool`, `use_skill`,
  `admin`, and `route`. `route` is the one tool beyond the core four, because
  the agent must call it during a task to select a tool.
- warden does not start Skills automatically from their description, the way
  Claude Code does. On-demand through `search` or `route` is the default. The one
  exception is [`auto_start`](#shipped): you opt in a named Skill, and warden
  loads it at every session start through the server instructions. This is for
  the few Skills that only work when they are always active.

Refer to the
[good first issues](https://github.com/chris-asmussen/warden/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22)
to start.
