# Installing `nostr-agent` in OpenCode

Point OpenCode at your local checkout of `nostr-agent`:

1. Add the directory path to your OpenCode `plugins` config (V2 directory-form entrypoint via `index.js`, or V1 via `.opencode/plugins/nostr-agent.js`).
2. Ensure `nak` is installed on `PATH` (`nak --version`). Install `ngit` too for git work.

This registers the `nostr` skill and a `nostr` command. Nothing is added to your sessions until the skill loads.
