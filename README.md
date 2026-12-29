<p align="center">
  <img src="assets/logo.svg" alt="nostr-agent logo" width="160" />
</p>

# nostr-agent

One Nostr skill for coding agents. It loads only when a task involves Nostr, and lets [`nak`](https://github.com/fiatjaf/nak) and [`ngit`](https://ngit.dev) do the work.

It covers:

- safe handling of keys, wallets and untrusted events
- NIP lookup, relays, profiles, encryption, direct messages, zaps and Blossom
- publishing repos, issues and pull requests on Nostr
- publishing static websites (nsites)
- publishing OCI container images (`ncontainer.io`)
- searching for existing Nostr projects before planning or building a tool
- security for Nostr clients
- an agent's own identity, checking its mentions and DMs, opening pictures sent to it, and replying

## Prerequisites

- **`nak`**, tested with v0.23.0. Check with `nak --version`, or install it:
  ```sh
  curl -sSL https://raw.githubusercontent.com/fiatjaf/nak/master/install.sh | sh
  ```
- **`ngit`** and `git-remote-nostr` for git work, tested with v3.3.0. See [ngit.dev](https://ngit.dev).
- **Python** 3.9+ for the agent's own identity, inbox and replies, and for editing events. No packages are needed.
- **Node.js 20+** for the OpenCode plugin and the tests.
- **[nostrbook-mcp](https://gitlab.com/soapbox-pub/nostrbook/-/blob/main/docs/mcp.md)** for looking up NIPs. The skill falls back to GitHub without it. It needs Node.js 24+, is licensed under AGPL-3.0, and contacts nostrbook.dev, GitHub and Nostr relays.
  ```sh
  npx -y @nostrbook/mcp@latest
  ```

The inbox check is a best effort: it can miss messages without a warning, and remote signers were tested with `nak bunker` only. See its [known limits](skills/nostr/references/identity.md#known-limits).

Reading needs no key. Before the first signature, the agent asks whether to generate a key, use one of yours, or use a remote signer. It saves the choice in `$XDG_CONFIG_HOME/nostr-agent/`.

## Installation

| Harness | How |
|---|---|
| Antigravity | Install this directory as a local plugin (`.antigravity-plugin/plugin.json`). |
| Claude Code | Register this directory as a marketplace (`.claude-plugin/marketplace.json`). |
| Codex | Register this directory as a marketplace (`.agents/plugins/marketplace.json`). |
| OpenCode | See [.opencode/INSTALL.md](.opencode/INSTALL.md). |
| Hermes Agent | `hermes plugins install sudocarlos/nostr-agent --enable`, then load it with `skill_view("nostr-agent:nostr")`. |

For Hermes, `hermes skills tap add sudocarlos/nostr-agent` only adds a search source. It does not install the skill.

## Tests

```sh
node --test tests/verify.mjs
python3 -m unittest discover -s tests
```

`tests/recipes.sh` runs the documented recipes on local relays with throwaway keys. It needs `nak`, `ngit` and `jq`.

## License

MIT — see [LICENSE](LICENSE).
