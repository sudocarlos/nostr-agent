# Contributing to `nostr-agent`

## Project Governance & Visibility

- **Visibility & Host:** Public on GitHub (`https://github.com/sudocarlos/nostr-agent`).
- **Default `plan-workflow` mode:** PR mode (branch + draft PR + CI verify gate; local-branch mode remains selectable when offline).
- **Scope:** Standalone Nostr knowledge pack. Keep scope focused on Nostr user and developer workflows (no unrelated general workflow skills).

## Repository Layout

- `skills/nostr/` — the only skill: `SKILL.md`, `references/` and `scripts/`. `SKILL.md` stays under 5 KB and its description under 1,024 characters.
- `tests/verify.mjs` — manifest sync, no-injection check, OpenCode V1/V2 tests, hygiene checks and shell syntax checks. Runs in CI.
- `tests/test_nostr_agent.py` — the logic of `nostr_agent.py`, with `tests/fake_nak.py` in place of `nak`. Runs in CI on Python 3.9 and a current version.
- `tests/recipes.sh` — the documented `nak` and `ngit` recipes and `nostr_agent.py` on loopback relays. `tests/fake-relay.mjs` plays relays that misbehave. CI has neither `nak` nor `ngit`, so run it yourself. It also needs `jq`.

## Harness Capability Matrix

No harness gets injected rules. The skill description is the only thing always in context.

| Harness | Manifest | Skills Discovery | Official References |
|---|---|---|---|
| Antigravity | `.antigravity-plugin/plugin.json` | `skills/` | [SDK Tools](https://antigravity.google/docs/sdk/tools/) |
| Claude Code | `.claude-plugin/plugin.json` | `skills/` | [Tools Reference](https://code.claude.com/docs/en/tools-reference) |
| Codex | `.codex-plugin/plugin.json` | `skills/` | [Config Reference](https://learn.chatgpt.com/docs/config-file/config-reference) |
| OpenCode | `package.json` + `index.js` | `.opencode/plugins/nostr-agent.js` | [Tools](https://opencode.ai/docs/tools/) |
| Hermes Agent | `plugin.json` (Portable Agent Plugins v1) | `skills/` (via `hermes plugins install`) | [Plugins](https://hermes-agent.nousresearch.com/docs/developer-guide/plugins), [Creating Skills](https://hermes-agent.nousresearch.com/docs/developer-guide/creating-skills) |

## Coding & Hygiene Rules

- **One script, no daemons:** `skills/nostr/scripts/nostr_agent.py` needs only `nak` and Python 3.9 with its standard library, because that is what macOS ships. It is a script because the sender filter must not depend on an agent retyping it. `nak` does everything that uses a Nostr key. The script never publishes.
- **CLI rules:** `<noun> <verb>` commands, data on stdout, notes on stderr, exit codes 0/1/2, no prompts, and `--dry-run` on every command that writes a file.
- **Key safety:** Never pass `nsec` or `nostr+walletconnect://` on argv, stdout, or logs. Use `NOSTR_SECRET_KEY` or a `0600` key file. Snippets set `NOSTR_SECRET_KEY=` before they read the file, or `nak` signs with its default key when that fails.
- **Portable paths & shell hygiene:** No personal hostnames, home paths (`/Users/`, `/root/`, `~/`), or shell heredocs/command substitutions (`<<`, `$(`) in skill code blocks.
- **Verification gate:** Every commit must pass `node --test tests/verify.mjs` and `python3 -m unittest discover -s tests`.
- **Recipe check:** Run `tests/recipes.sh` after changing a documented command or `nostr_agent.py`, and after upgrading `nak` or `ngit`.
- **Prefer `nak` and `ngit`:** Document their commands instead of wrapping them.
- **Version bumps:** Keep `version` identical across all 6 manifests (`plugin.json`, `.antigravity-plugin/plugin.json`, `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, `.codex-plugin/plugin.json`, `package.json`) and `VERSION` in `nostr_agent.py`.
- **Dual plugin manifest note:** Root `plugin.json` targets Hermes Portable Agent Plugins v1 (`$schema`, `author` object, `keywords`, `license`), while `.antigravity-plugin/plugin.json` holds Antigravity UI fields (`displayName`, `suggestedPrompts`). Keep `name`, `version`, and `description` identical in both.
