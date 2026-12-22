<p align="center">
  <img src="assets/logo.svg" alt="nostr-agent logo" width="160" />
</p>

# nostr-agent

A standalone, multi-harness Nostr plugin — rules, protocol/git/security/DM skills, Nostr-first open-source scouting (`ngitscout`), and a stdlib+`nak` CLI (`nostrctl`) — for agents developing for and using Nostr.

## Prerequisites

- **`nak`** (required — verified on `v0.22.3+`; check with `nak --version`). Install from [github.com/fiatjaf/nak](https://github.com/fiatjaf/nak):
  ```sh
  curl -sSL https://raw.githubusercontent.com/fiatjaf/nak/master/install.sh | sh
  ```
- **Python 3** (stdlib only — zero `pip`/`uv` packages required).
- **Node.js 20+** (for hooks, OpenCode entrypoint, and `tests/verify.mjs`).

Read-only commands work keyless. On first signing use, the agent asks the operator whether to generate and save a static new `npub` (under `$XDG_CONFIG_HOME/nostr-agent/`), use an operator-provided key (`NOSTR_SECRET_KEY` / `--nsec-file <0600-path>`), or use NIP-46 remote bunker signing, then reuses that saved identity in future sessions.

## Included Skills (5)

| Skill | Purpose |
|---|---|
| `nostr` | Core protocol workflow: NIP lookup, event kinds, `nak` cheat sheet & gotchas, NIP-44/59 encryption, NIP-57/47 zaps & wallet custody, Blossom BUD-04 security, relay policy/audits, `fiatjaf.com/nostr` Go migration, and `scripts/nostrctl.py`. |
| `nostr-git` | Publishing repos, issues (kind 1621), status events (1630–1633), and PRs on NIP-34 GRASP / `ngit` forges, plus GRASP-01 server notes and NIP-34 browser UI guidance. |
| `nostr-security` | XSS prevention, URL/CSS canonicalization, restrictive CSP, and mandatory `-a` author-filtering for trust-sensitive Nostr queries. |
| `nostr-dms` | Protocol-level NIP-17 gift-wrapped DMs (kind 14 -> 13 -> 1059), kind-10050 DM relays, NIP-44 encryption, and NIP-05 identity rules. |
| `ngitscout` | Nostr-first open-source scouting across NIP-34 (SHA-256-verified baseline downloaded from GitHub on first use + `fresh` relay crawl), GitHub, and GitLab (`scripts/ngitscout.py`). |

Offline, `ngitscout nostr` searches available cached data under `$XDG_CACHE_HOME/ngitscout/` (default `$HOME/.cache/ngitscout/`). An empty cache yields no matches.

## Installation by Harness

### Antigravity
Install as a local plugin directory pointing to this repo (uses `.antigravity-plugin/plugin.json`, `rules/AGENTS.md`, `hooks.json`, and `skills/`).

### Claude Code
Register this directory via `.claude-plugin/marketplace.json` / `.claude-plugin/plugin.json` (injects `rules/AGENTS.md` + `harnesses/claude-code/AGENTS.md` on `SessionStart`).

### Codex
Register this directory via `.agents/plugins/marketplace.json` / `.codex-plugin/plugin.json` (injects `rules/AGENTS.md` + `harnesses/codex/AGENTS.md` on `SessionStart`).

### OpenCode
See [.opencode/INSTALL.md](.opencode/INSTALL.md). Point OpenCode at this repo directory (`index.js` for V2 or `.opencode/plugins/nostr-agent.js` for V1). Uses `# Nostr Agent Rules` as its idempotent marker.

### Hermes Agent
Install as a Portable Agent Plugins v1 package (`plugin.json` + `skills/`):
```bash
hermes plugins install sudocarlos/nostr-agent --enable
```
Plugin-shipped skills are namespaced and load explicitly via `skill_view("nostr-agent:<skill>")`.

`hermes skills tap add sudocarlos/nostr-agent` only registers this repo as a search source for `hermes skills search`; it does not install any skills.

## Optional add-ons

[nostrbook-mcp](https://gitlab.com/soapbox-pub/nostrbook/-/blob/main/docs/mcp.md) gives MCP clients access to Nostr documentation and relay queries. It is optional, requires Node.js 24+, and is licensed under AGPL-3.0. It contacts nostrbook.dev, GitHub, and Nostr relays.

```sh
npx -y @nostrbook/mcp@latest
```

## Verification

```bash
node --test tests/verify.mjs
```

## License

MIT — see [LICENSE](LICENSE).
