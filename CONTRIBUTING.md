# Contributing to `nostr-agent`

## Project Governance & Visibility

- **Visibility & Host:** Public on GitHub (`https://github.com/sudocarlos/nostr-agent`).
- **Default `plan-workflow` mode:** PR mode (branch + draft PR + CI verify gate; local-branch mode remains selectable when offline).
- **Scope:** Standalone Nostr knowledge pack. Keep scope focused on Nostr user and developer workflows (no unrelated general workflow skills).

## Repository Layout

- `rules/AGENTS.md` — harness-neutral Nostr user & developer rules (must not mention harness names).
- Each harness's `AGENTS.md` under `harnesses/` — thin harness-specific notes for Antigravity, Claude Code, Codex, and OpenCode.
- `skills/<name>/` — self-contained skills (`SKILL.md`, optional `references/`, `scripts/`, `data/`).
- `tests/verify.mjs` — manifest version-sync, SessionStart hook checks, OpenCode V1/V2 tests, hygiene checks, and offline Python unit tests.

## Harness Capability Matrix

| Harness | Manifest | Rules Injection | Skills Discovery | Official References |
|---|---|---|---|---|
| Antigravity | `.antigravity-plugin/plugin.json` | Auto-loads `rules/AGENTS.md` + `hooks.json` (`harnesses/antigravity/AGENTS.md`) | `skills/` | [SDK Tools](https://antigravity.google/docs/sdk/tools/) (SDK wire names), [Hooks](https://antigravity.google/docs/hooks/), [SDK Lifecycle](https://antigravity.google/docs/sdk/lifecycle/) (+ live App/CLI tool list) |
| Claude Code | `.claude-plugin/plugin.json` | `hooks/claude-code-hooks.json` (`rules` + `harnesses/claude-code`) | `skills/` | [Tools Reference](https://code.claude.com/docs/en/tools-reference) |
| Codex | `.codex-plugin/plugin.json` | `hooks/codex-hooks.json` (`rules` + `harnesses/codex`) | `skills/` | [Config Reference](https://learn.chatgpt.com/docs/config-file/config-reference), [Subagents](https://learn.chatgpt.com/codex/agent-configuration/subagents) (+ live tool list; no single tool table) |
| OpenCode | `package.json` + `index.js` | `.opencode/plugins/nostr-agent.js` (top-level sessions only, marker `# Nostr Agent Rules`) | `skills/` | [Tools](https://opencode.ai/docs/tools/) |
| Hermes Agent | `plugin.json` (Portable Agent Plugins v1) | N/A (skill frontmatter + `SKILL.md`) | `skills/` (via `hermes plugins install`) | [Plugins](https://hermes-agent.nousresearch.com/docs/developer-guide/plugins), [Creating Skills](https://hermes-agent.nousresearch.com/docs/developer-guide/creating-skills) |

## Coding & Hygiene Rules

- **Zero third-party Python dependencies:** `ngitscout.py` and `nostrctl.py` must remain Python stdlib + `nak` binary only.
- **Key safety:** Never pass `nsec` or `nostr+walletconnect://` on argv, stdout, or logs. Use `NOSTR_SECRET_KEY` or a `0600` `--nsec-file`.
- **Portable paths & shell hygiene:** No personal hostnames, home paths (`/Users/`, `/root/`, `~/`), or shell heredocs/command substitutions (`<<`, `$(`) in skill code blocks.
- **Verification gate:** Every commit must pass `node --test tests/verify.mjs`.
- **Version bumps:** Keep `version` identical across all 6 manifests (`plugin.json`, `.antigravity-plugin/plugin.json`, `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, `.codex-plugin/plugin.json`, `package.json`).
- **Dual plugin manifest note:** Root `plugin.json` targets Hermes Portable Agent Plugins v1 (`$schema`, `author` object, `keywords`, `license`), while `.antigravity-plugin/plugin.json` holds Antigravity UI fields (`displayName`, `suggestedPrompts`). Keep `name`, `version`, and `description` identical in both.
