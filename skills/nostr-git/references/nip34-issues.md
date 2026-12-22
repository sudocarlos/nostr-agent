# NIP-34 issues & status: protocol-native task queue

Issues on a NIP-34 repo are plain nostr events, so a forge issue board is a
durable, human-visible task queue with no web service behind it. Distilled
from NIP-34 (github.com/nostr-protocol/nips, `34.md`).

## Event kinds
| Kind | Meaning |
|---|---|
| 1621 | Issue root: markdown `content`, optional `subject` tag, one or more `t` label tags |
| 1617 / 1618 / 1619 | Patches / PRs / PR updates (context around a task) |
| 1630 / 1631 / 1632 / 1633 | Status: Open (default) / Applied-Merged-Resolved / Closed / Draft |
| NIP-22 | Reply/comment events for issues, patches and PRs |

## Tags that matter
- **Issue (1621):** `a` = `30617:<owner-pubkey>:<repo-id>`, `p` = owner pubkey,
  optional `subject`, optional `t` labels.
- **Status (1630-1633):** `e` = root issue/patch/PR id with `root` marker
  (plus `reply` marker pointing at an accepted revision root); a `1631`
  carries `q` per merged patch id and `merge-commit` / `applied-as-commits`
  ids. Tag the repo owner and root author with `p` and include the repo `a` tag
  (`30617:<owner>:<repo>`) so board queries can find the event.
- **Routing:** issues (like patches) SHOULD go to the relays named in the repo
  announcement's `relays` tag; include the repo `a` tag.

## Inspect, create and change status

From a checkout with `nip34.json`, run `nak git issue` for open issues, `nak git issue --all` for all states, or `nak git issue "$ROOT"` for one thread. An unambiguous prefix works for inspection. To query raw events by address, use `nak req -k 1621 -t a="$REPO" "$RELAY"` on each announced relay.

For noninteractive writes, load the approved signer into `NOSTR_SECRET_KEY` as described in [key custody](../../nostr/references/nak.md#key-custody--version). Set `REPO` to `30617:<owner-hex>:<repo-id>` and `OWNER` to its hex pubkey. Choose **one** preview below and save it outside the checkout. With no relay arguments, `nak event` signs locally. Review the signer, tags, body and ID before publishing.

```sh
nak event -k 1621 -t a="$REPO" -p "$OWNER" -t subject="Bug in empty feeds" -t t=bug -c @issue.md < /dev/null > issue.json
```

`nak` splits `-t` values at `;`, so leave it out of subjects.

For status, set `ROOT` to the full original issue, PR or patch ID and `AUTHOR` to its author's hex pubkey. Use `1632` to close, `1630` to reopen, `1633` for draft or `1631` to mark resolved or applied.

```sh
nak event -k 1632 -t e="$ROOT;;root" -p "$OWNER" -p "$AUTHOR" -t a="$REPO" -c "Superseded" < /dev/null > status.json
```

## Publish and verify a saved event

Set `FILE` to a file containing just the reviewed signed event, `ID` to its full `id`, and `CTL` to the path to `skills/nostr/scripts/nostrctl.py`. Substitute the complete, reviewed relay set from the kind-30617 announcement for the two relay variables. Stop if verification fails.

```sh
nak verify < "$FILE" && nak event "$RELAY1" "$RELAY2" < "$FILE"
```

After any publication attempt, check every relay, even if the write reported an error. Retry only confirmed missing writes with the same signed file.

```sh
python3 "$CTL" readback "$ID" --relays "$RELAY1" "$RELAY2"
```

**Authentication-required relays.** `nostrctl readback` can report `MISSING` when the relay refuses anonymous reads. NIP-42 authentication identifies the signer to the relay. Only use it with an approved identity and destination. If the write was refused for lack of authentication, retry that relay alone.

```sh
nak verify < "$FILE" && nak event --auth "$RELAY" < "$FILE"
```

For authenticated readback, require the exact event ID in the response.

```sh
nak req --auth -i "$ID" "$RELAY"
```

For any `nak req` query, check stderr even on exit zero. Treat refusals and timeouts as inconclusive. Retry with `--auth` when authorized or report the unresolved check.

**Check author closures directly.** In local tests, `nak git issue` v0.23.0 showed the repo owner's closure but still showed an issue as open after its non-maintainer author closed it. If status matters, query each relay and apply the [NIP-34 status rule](https://github.com/nostr-protocol/nips/blob/master/34.md#status) below.

```sh
nak req -k 1630 -k 1631 -k 1632 -k 1633 -t e="$ROOT" "$RELAY"
```

## Rules
- A root issue/patch/PR is Open by default; the MOST RECENT Status event (by
  `created_at`) from the issue author OR a maintainer is the valid one. So:
  open a task = publish a `1621` with subject + labels; close it = publish a
  `1631` (resolved) or `1632` (closed) against the root id. Don't expect to
  mutate the root event.
- Issues are NON-replaceable: there is no edit. A wrong claim inside a task
  body stays wrong on the board — carry the correction in the resolution
  `1631`'s content, not by republishing the issue.
- Most-recent-status-wins cuts both ways: a kind-1630 note published to a
  closed issue REOPENS it (use deliberately when a card closed at one
  scope's worth of work and later work extends that scope — the note's
  content states what completed and what remains).

## Board operation (epic → task decomposition, verified end to end)
- Layer the board: a handful of epic `1621`s mirroring the roadmap sections,
  then granular task `1621`s under each. NIP-34 has no parent-child link, so
  bind a task to its epic with BOTH a label (`epic-<n>`) and an explicit
  "epic of the **<name>** epic" line in the body naming the epic. Encode the
  execution order in the subject prefix (`P0·CP1 · ...`) so the board sorts
  by priority without extra machinery.
- Size tasks as single delegation units: one focused coding session, its own
  acceptance checkboxes, its own verification gate — and state dependencies
  in the body ("Depends on CP1") so an orchestrator can chain them without
  re-deriving the graph.
- Stage the whole board as FILES before publishing: a generator script that
  writes one markdown body per issue + a manifest.json (key, subject, labels,
  priority), and a publish script that takes the staging directory as an
  argument (epics dir vs tasks dir share one script). This makes edits →
  republish deterministic and keeps issue bodies in reviewable files. Keep
  the staging dir OUTSIDE the repo (a sibling projects dir), not in docs/.
- Close a task with a `1631` whose content IS the completion evidence:
  what changed (files/commits), the verification that was run (build/test
  output), and any corrections to the task body's claims. The status event
  is the durable handoff record — a human reviewing the board later reads
  the `1631`, not the session.
- Read back BOTH layers after publishing (count tasks per epic label against
  the manifest) before declaring the board live.
- **Open-set query:** on every relay used for publication, fetch the issues with
  the kind-1621 `a`-tag query and each issue's statuses with the kind-1630 to
  1633 `e`-tag query (both above). An issue is open unless its newest authorized
  status across those relays is 1631, 1632 or 1633. Include reopenings and
  ignore unrelated signers.
- Close a batch by generating the `1631` events from a script file (one
  `nak event -k 1631 -c <resolution> -t e="<issue>;;root" -t p=<owner> -t a=<repo-atag>`
  per issue, saved for review before publishing) rather than
  hand-typing each call — deterministic, reviewable, and easy to re-run when
  a relay drops one event and the open-set query above still flags it.
- Read back every status event on EACH relay it was addressed to, right after
  the nak call: a relay can report `success` on the write and still not serve
  the event on query. To recover, fetch the full signed event JSON from a
  relay that DOES hold it (`nak req -k <kind> -t e=<issue> ...`) and
  verbatim-republish via stdin to the missing relay
  (`cat event.json | nak event <relay>`) — same id, same sig, no re-signing.
  Never re-create the event with `nak event -k ... -c ...`: that mints a new
  id and the board ends up with two different status rows for one landing.
- A landing that completes only PART of an epic must not close the epic:
  cite the remaining sub-items in the task's `1631`, attach a kind-1630
  status note to the epic itself, and close the epic only when
  every task bound to it is closed AND the epic's own body has no unchecked
  boxes — the open-set query treats an open epic as work remaining, so a
  premature close silently drops real backlog. This is the standard
  orchestrator rhythm for fan-out waves, not an optional extra: close each
  sub-card with a `1631` naming its commit + verification, then one `1630`
  on the epic per wave listing what landed and what remains — the epic's
  status history becomes a readable progress log a human can audit without
  reading the sessions.
- An epic `1631` never closes its sub-cards: right after publishing it, run
  the open-set reconciliation and close any sub-card whose landed work the
  epic text references but that has no closure event of its own — wave `1630`
  progress notes do not count as closures, and only the mechanical query, not
  the epic's prose, reveals a skipped sub-card.
