"""Plays `nak` for test_nostr_agent.py. Reads its world from $FAKE_NAK/world.json and logs each call.

"Encryption" is `enc:<peer>:<plaintext>`, and an event is valid when its `sig` is `good`.
"""
import json
import os
import pathlib
import sys
import time

home = pathlib.Path(os.environ["FAKE_NAK"])
world = json.loads((home / "world.json").read_text())
secret = os.environ.get("NOSTR_SECRET_KEY")
args = sys.argv[1:]
with open(home / "calls.jsonl", "a") as log:
    log.write(json.dumps({"args": args, "secret": secret, "pid": os.getpid()}) + "\n")


def fail(message, status=1):
    print(message, file=sys.stderr)
    sys.exit(status)


def flag(name):
    return args[args.index(name) + 1]


if args[0] == "decode":
    print(world["npubs"][args[1]])
elif args[:2] == ["key", "public"]:
    print(world["keys"].get(sys.stdin.read().strip(), "invalid"))
elif args[0] == "verify":
    events = [json.loads(line) for line in sys.stdin]
    if not events or any(event.get("sig") != "good" for event in events):
        fail("invalid event")
elif args[0] == "decrypt":
    text = sys.stdin.read()
    if "SILENT" in text or world.get("signer") == "dead":
        time.sleep(60)
    if world.get("signer") == "rejects":
        fail(f"failed to connect to bunker {secret}: response error: no")
    prefix = f"enc:{flag('-p')}:"
    if not text.startswith(prefix):
        fail("failed to decrypt: response error: bad" if secret.startswith("bunker://") else "failed to decrypt")
    print(text[len(prefix):])
elif args[0] == "event":
    if world.get("signer") == "dead":
        time.sleep(60)
    print(json.dumps({"id": "e" * 64, "pubkey": world["signer_pubkey"], "kind": 1, "created_at": 1, "tags": [],
                      "content": "check", "sig": "good"}))
elif args[0] == "req":
    relay = world["relays"].get(args[-1], {"status": 3, "err": f"failed to connect to any\n{args[-1]} is down"})
    time.sleep(relay.get("sleep", 0))
    if relay.get("no_challenge") and "--force-pre-auth=true" in args:
        fail("no challenge, can't AUTH", 3)
    if relay.get("refuses") and "--force-pre-auth=true" in args:
        fail("authenticating as x\nrefused", 3)
    found = [event for event in relay.get("events", []) if event["kind"] == int(flag("-k"))]
    if "-u" in args:
        found = [event for event in found if int(flag("-s")) <= event["created_at"] <= int(flag("-u"))]
    found.sort(key=lambda event: -event["created_at"])
    for event in found[:relay.get("cap")]:
        print(json.dumps(event))
    fail(relay.get("err", ""), relay.get("status", 0))
