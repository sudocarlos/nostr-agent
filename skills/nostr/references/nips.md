# Maintain NIP support documentation

When creating or modifying a Nostr project, look for an existing NIP inventory in its README, contributing guide, protocol documentation or other project docs. Follow the established location, heading and format. If no inventory exists, add a **NIP Support** section to `CONTRIBUTING.md`, creating the file if needed.

List the NIPs the project relies on, including functionality provided by dependencies. Link each entry to its authoritative specification and describe the functionality actually implemented, including partial support and known deviations. Record the spec revision when compatibility depends on it.

Consult the relevant specifications before implementing, modifying or reviewing related code, and include this instruction for contributors in the project documentation. Verify protocol behavior against the specs and keep the inventory current as NIP usage changes.

## Example contributing section

Adapt this example to the project's actual functionality and existing documentation conventions.

```markdown
## NIP Support

| Specification | Implemented functionality |
|---|---|
| [NIP-01](https://github.com/nostr-protocol/nips/blob/master/01.md) | Event creation, signing and relay subscriptions |
| [NIP-19](https://github.com/nostr-protocol/nips/blob/master/19.md) | Encoding and decoding `npub` and `note` identifiers (partial support) |

Consult the relevant NIP specifications before modifying related code.
Keep this table current as NIP usage changes.
```
