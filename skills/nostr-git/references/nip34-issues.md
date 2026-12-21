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
  ids. Also attach `p` = the acting pubkey and the repo `a` tag
  (`30617:<owner>:<repo>`) to every status event — board queries and
  reconciliation filters on them, and plain relays accept them fine.
- **Routing:** issues (like patches) SHOULD go to the relays named in the repo
  announcement's `relays` tag; include the repo `a` tag.

## CLI shortcuts (`nostrctl.py git`)
Prefer `nostrctl.py git` over hand-rolled `nak` pipelines for creating, inspecting, and triaging issues:
```bash
# Open a kind-1621 issue with multi-relay readback
python3 ../nostr/scripts/nostrctl.py git issue \
  --repo 30617:<owner-hex>:<repo> \
  --subject "Bug: empty feed crashes parser" \
  --body-file issue.md \
  -t bug

# Inspect one issue/PR/patch by full 64-char ID or 8+ char prefix (includes status history & NIP-22 comments)
python3 ../nostr/scripts/nostrctl.py git show <id-or-8char-prefix> --repo 30617:<owner-hex>:<repo>

# Reconcile open issues mechanically
python3 ../nostr/scripts/nostrctl.py git list 30617:<owner-hex>:<repo> --type issues --state open
```

## Rules
- A root issue/patch/PR is Open by default; the MOST RECENT Status event (by
  `created_at`) from the issue author OR a maintainer is the valid one. So:
  open a task = publish a `1621` with subject + labels; close it = publish a
  `1631` (resolved) or `1632` (closed) against the root id. Don't expect to
  mutate the root event.
- Verify after publishing by re-querying the kind on the repo's relays
  (`nak req -k 1621 -k 1631 -a ...`; for one issue's status rows,
  `nak req -k 1631 -t e=<root-id> --limit N`); publish-tool success output is
  not proof — same readback discipline as the verify-a-publish pitfall in
  SKILL.md.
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
- Reconcile the open set mechanically, not by eyeball: `nak req -k 1621 -t a=<repo-atag>`
  filtered to the owner pubkey, minus the `e`-referenced ids in the owner's
  `nak req -k 1631` closures, = still-open tasks. Query EVERY layer on the
  SAME relay set you publish to — a closure that landed on only one relay
  leaves the issue permanently "open" to any query run on the other one, and
  a single-relay issue query misses issues only the other relay holds.
- Close a batch by generating the `1631` events from a script file (one
  `nak event -k 1631 -c <resolution> -t e="<issue>;;root" -t p=<owner> -t a=<repo-atag>`
  per issue, all target relays named in the one nak invocation) rather than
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
