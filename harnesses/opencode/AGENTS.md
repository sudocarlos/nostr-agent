# Nostr Agent Harness Notes (OpenCode)

- **Session scoping:** Rules are injected once into top-level sessions using marker `# Nostr Agent Rules` (child subagent sessions are skipped). Never echo `nsec`, `bunker://`, or `nostr+walletconnect://` in tool output.
