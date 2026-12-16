#!/usr/bin/env python3
"""nostrctl — consolidated stdlib + nak CLI for Nostr user and developer chores.

Subcommands:
  nostrctl identity show|init             inspect or initialize persistent agent identity
  nostrctl hex <npub|hex>                 convert npub <-> hex (BIP-173 bech32, offline)
  nostrctl fetch <npub|hex>               resilient nak req wrapper (stdin=DEVNULL, no --uniq)
  nostrctl republish <file> --to R[,R]    verbatim signed-event rebroadcast via nak event
  nostrctl patch <file> ...               update tags on replaceable/addressable event + publish
  nostrctl readback <id...> --relays R    verify event IDs exist on target relays
  nostrctl relay-list ...                 inspect or edit NIP-65 kind-10002 relay lists
  nostrctl probe nip11 <relay...>         concurrent HTTP NIP-11 software & bucket classifier
  nostrctl probe health <relay...>        live nak req -l 1 relay reachability check
  nostrctl crawl ...                      kind-30617 crawl via nak + Python dedupe
  nostrctl verify-ids <file.jsonl>        NIP-01 SHA-256 canonical event-ID spot-check
  nostrctl blossom-upload <file> <url>    BUD-11 padded-base64 PUT /upload + GET hash verify

Design rules:
- 100% Python stdlib + `nak` binary on PATH (zero third-party Python dependencies).
- Signing key comes ONLY from NOSTR_SECRET_KEY env or --nsec-file <0600-path>.
  Never accepts nsec as a positional/value arg and never prints or logs secrets.
- Read-only subcommands work keyless.
"""
import argparse
import base64
import concurrent.futures
import hashlib
import json
import os
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

VERSION = "0.1.0"
UA = f"nostrctl/{VERSION} (stdlib; nak-first)"
CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
DEFAULT_RELAYS = ["wss://relay.primal.net", "wss://relay.snort.social"]
SSL_CONTEXT = ssl.create_default_context()
DEBUG = False

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_CRAWL_RELAYS = os.path.join(SKILL_DIR, "references", "ngit-crawl-relays.txt")


def _debug(msg):
    if DEBUG:
        print(f"[debug] {msg}", file=sys.stderr)


def _err(msg, code=1):
    print(f"[nostrctl: {msg}]", file=sys.stderr)
    sys.exit(code)


# ---------- bech32 (npub <-> hex, stdlib BIP-173) ----------


def _polymod(values):
    gen = [0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3]
    chk = 1
    for v in values:
        b = chk >> 25
        chk = (chk & 0x1FFFFFF) << 5 ^ v
        for i in range(5):
            chk ^= gen[i] if ((b >> i) & 1) else 0
    return chk


def _hrp_expand(hrp):
    return [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp]


def _convertbits(data, frombits, tobits, pad=True):
    acc = 0
    bits = 0
    ret = []
    maxv = (1 << tobits) - 1
    max_acc = (1 << (frombits + tobits - 1)) - 1
    for value in data:
        if value < 0 or (value >> frombits):
            raise ValueError("invalid bech32 value")
        acc = ((acc << frombits) | value) & max_acc
        bits += frombits
        while bits >= tobits:
            bits -= tobits
            ret.append((acc >> bits) & maxv)
    if pad:
        if bits > 0:
            ret.append((acc << (tobits - bits)) & maxv)
    elif bits >= frombits or ((acc << (tobits - bits)) & maxv):
        raise ValueError("invalid bech32 padding")
    return ret


def npub_to_hex(addr):
    addr = addr.strip()
    if len(addr) == 64:
        try:
            bytes.fromhex(addr)
            return addr.lower()
        except ValueError:
            pass
    low = addr.lower()
    if low != addr and addr.upper() != addr:
        raise ValueError("mixed-case bech32 string")
    pos = low.rfind("1")
    if pos < 1 or pos + 7 > len(low):
        raise ValueError("invalid bech32 format")
    hrp = low[:pos]
    if hrp != "npub":
        raise ValueError(f"expected hrp 'npub', got {hrp!r}")
    try:
        data = [CHARSET.index(c) for c in low[pos + 1 :]]
    except ValueError as e:
        raise ValueError("invalid bech32 character") from e
    if _polymod(_hrp_expand(hrp) + data) != 1:
        raise ValueError("invalid bech32 checksum")
    raw = bytes(_convertbits(data[:-6], 5, 8, pad=False))
    if len(raw) != 32:
        raise ValueError(f"expected 32 bytes, got {len(raw)}")
    return raw.hex()


def hex_to_npub(hex_str):
    hex_str = hex_str.strip().lower()
    if len(hex_str) != 64:
        raise ValueError("hex pubkey must be 64 hex chars")
    raw = bytes.fromhex(hex_str)
    data = _convertbits(raw, 8, 5, pad=True)
    poly = _polymod(_hrp_expand("npub") + data + [0] * 6) ^ 1
    checksum = [(poly >> 5 * (5 - i)) & 31 for i in range(6)]
    return "npub1" + "".join(CHARSET[d] for d in data + checksum)


def compute_event_id(ev):
    ser = json.dumps(
        [0, ev["pubkey"], ev["created_at"], ev["kind"], ev["tags"], ev["content"]],
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(ser).hexdigest()


# ---------- nak & key custody helpers ----------


def find_nak():
    found = shutil.which("nak")
    if found:
        return found
    local_bin = os.path.join(os.path.expanduser("~"), ".local", "bin", "nak")
    if os.path.isfile(local_bin) and os.access(local_bin, os.X_OK):
        return local_bin
    _err("nak binary not found on PATH (install nak first)", code=1)


def _identity_dir():
    root = os.environ.get("XDG_CONFIG_HOME") or os.path.join(
        os.path.expanduser("~"), ".config"
    )
    return os.path.join(root, "nostr-agent")


def _identity_meta_path():
    return os.path.join(_identity_dir(), "identity.json")


def _default_key_path():
    return os.path.join(_identity_dir(), "agent.nsec")


def _default_bunker_path():
    return os.path.join(_identity_dir(), "bunker.uri")


def _write_secret_file(path, secret):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(secret.strip() + "\n")


def _check_secret_permissions(path, label):
    if os.name != "posix":
        return
    try:
        mode = stat.S_IMODE(os.stat(path).st_mode)
    except OSError as e:
        _err(f"cannot stat {label} {path}: {e.strerror or e}", code=2)
    if mode & 0o077:
        _err(
            f"{label} {path} has insecure permissions ({oct(mode)}); run: chmod 600 {path}",
            code=2,
        )


def _read_first_line(path, label, require_0600=False):
    if require_0600:
        _check_secret_permissions(path, label)
    try:
        with open(path, encoding="utf-8") as fh:
            lines = [ln.strip() for ln in fh.read().splitlines() if ln.strip()]
    except OSError as e:
        _err(f"cannot read {label} {path}: {e.strerror or e}", code=2)
    if not lines:
        _err(f"empty {label}: {path}", code=2)
    return lines[0]


def load_saved_identity():
    meta_path = _identity_meta_path()
    if not os.path.isfile(meta_path):
        return None
    try:
        with open(meta_path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None


def load_signing_env(nsec_file=None):
    env = os.environ.copy()
    if nsec_file:
        env["NOSTR_SECRET_KEY"] = _read_first_line(nsec_file, "--nsec-file", require_0600=True)
        return env
    if env.get("NOSTR_SECRET_KEY"):
        return env
    saved = load_saved_identity()
    if saved:
        key_path = saved.get("secret_file")
        if key_path and os.path.isfile(key_path):
            env["NOSTR_SECRET_KEY"] = _read_first_line(
                key_path, "saved identity secret", require_0600=True
            )
            return env
    _err(
        "no signing identity configured — ask the operator on first use and run "
        "`nostrctl identity init --generate|--nsec-file|--bunker-file`, "
        "or set NOSTR_SECRET_KEY / --nsec-file",
        code=2,
    )


def run_nak(args, stdin_text=None, timeout=60, env=None, exit_on_timeout=True):
    nak_bin = find_nak()
    cmd = [nak_bin] + list(args)
    _debug("RUN " + " ".join(cmd))
    try:
        return subprocess.run(
            cmd,
            input=stdin_text,
            stdin=None if stdin_text is not None else subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
    except subprocess.TimeoutExpired:
        if not exit_on_timeout:
            return subprocess.CompletedProcess(cmd, 124, "", f"nak timed out after {timeout}s")
        _err(f"nak timed out after {timeout}s", code=1)
    except OSError as e:
        _err(f"failed to run nak: {e}", code=1)


def _normalize_relay_url(url):
    raw = url.strip()
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme and parsed.netloc:
        path = parsed.path.rstrip("/")
        return urllib.parse.urlunsplit(
            (parsed.scheme.lower(), parsed.netloc.lower(), path, parsed.query, "")
        )
    return raw.rstrip("/")


def parse_relays(raw_list):
    out = []
    for item in raw_list or []:
        for part in item.split(","):
            part = part.strip()
            if part:
                if not part.startswith(("ws://", "wss://")):
                    part = "wss://" + part
                out.append(part)
    return out


def parse_jsonl_events(text):
    events = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and "id" in obj and "kind" in obj:
            events.append(obj)
    return events


def read_events_file(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return parse_jsonl_events(fh.read())
    except OSError as e:
        _err(f"cannot read {path}: {e.strerror or e}", code=2)


# ---------- subcommands ----------


def cmd_identity_show(args):
    saved = load_saved_identity()
    if not saved:
        if args.json:
            print(json.dumps({"configured": False, "config_dir": _identity_dir()}))
        else:
            print("unconfigured (ask operator on first use: generate new npub, provide key, or use bunker)")
        sys.exit(1)
    safe = {k: v for k, v in saved.items() if k != "secret"}
    safe["configured"] = True
    if args.json:
        print(json.dumps(safe, indent=1))
    else:
        print(f"mode={safe.get('mode')} npub={safe.get('npub') or '(bunker)'} secret_file={safe.get('secret_file')}")


def cmd_identity_init(args):
    existing = load_saved_identity()
    if existing and not args.force:
        _err(
            f"identity already saved ({existing.get('mode')} {existing.get('npub') or ''}) — "
            "pass --force only if the operator explicitly asked to replace it",
            code=2,
        )
    meta_path = _identity_meta_path()
    if args.dry_run:
        mode = (
            "generated"
            if args.generate
            else "operator-key"
            if args.nsec_file
            else "bunker"
            if args.bunker_file
            else None
        )
        if not mode:
            _err("choose one of --generate, --nsec-file <path>, or --bunker-file <path>", code=2)
        plan = {
            "dry_run": True,
            "mode": mode,
            "meta_path": meta_path,
            "secret_file": (
                _default_key_path()
                if args.generate
                else os.path.abspath(args.nsec_file)
                if args.nsec_file
                else _default_bunker_path()
            ),
        }
        if args.json:
            print(json.dumps(plan, indent=1))
        else:
            print(f"[dry-run] would save {mode} identity to {meta_path}")
        return

    os.makedirs(_identity_dir(), mode=0o700, exist_ok=True)

    if args.generate:
        gen = run_nak(["key", "generate"], timeout=15)
        if gen.returncode != 0 or not gen.stdout.strip():
            _err(gen.stderr.strip() or "nak key generate failed", code=1)
        sec_hex = gen.stdout.strip().splitlines()[0].strip()
        pub = run_nak(["key", "public"], stdin_text=sec_hex + "\n", timeout=15)
        if pub.returncode != 0 or not pub.stdout.strip():
            _err(pub.stderr.strip() or "nak key public failed", code=1)
        pub_hex = pub.stdout.strip().splitlines()[0].strip()
        npub = hex_to_npub(pub_hex)
        key_path = _default_key_path()
        _write_secret_file(key_path, sec_hex)
        meta = {"mode": "generated", "npub": npub, "pubkey": pub_hex, "secret_file": key_path}
    elif args.nsec_file:
        sec = _read_first_line(args.nsec_file, "--nsec-file", require_0600=True)
        pub = run_nak(["key", "public"], stdin_text=sec + "\n", timeout=15)
        if pub.returncode != 0 or not pub.stdout.strip():
            _err(pub.stderr.strip() or "invalid key in --nsec-file", code=2)
        pub_hex = pub.stdout.strip().splitlines()[0].strip()
        npub = hex_to_npub(pub_hex)
        meta = {
            "mode": "operator-key",
            "npub": npub,
            "pubkey": pub_hex,
            "secret_file": os.path.abspath(args.nsec_file),
        }
    elif args.bunker_file:
        uri = _read_first_line(args.bunker_file, "--bunker-file", require_0600=True)
        if not uri.startswith("bunker://"):
            _err("--bunker-file must contain a bunker:// URI", code=2)
        dest = _default_bunker_path()
        _write_secret_file(dest, uri)
        meta = {"mode": "bunker", "npub": args.npub or "", "secret_file": dest}
    else:
        _err("choose one of --generate, --nsec-file <path>, or --bunker-file <path>", code=2)

    _write_secret_file(meta_path, json.dumps(meta, indent=2))
    if args.json:
        print(json.dumps(meta, indent=1))
    else:
        print(f"saved {meta['mode']} identity: {meta.get('npub') or '(bunker)'}")


def cmd_hex(args):
    val = args.value.strip()
    try:
        if val.lower().startswith("npub1"):
            hx = npub_to_hex(val)
            npub = hex_to_npub(hx)
        else:
            npub = hex_to_npub(val)
            hx = npub_to_hex(npub)
    except ValueError as e:
        _err(f"invalid npub/hex: {e}", code=2)
    if args.json:
        print(json.dumps({"hex": hx, "npub": npub}))
    else:
        print(hx if val.lower().startswith("npub1") else npub)


def cmd_fetch(args):
    try:
        author = npub_to_hex(args.pubkey)
    except ValueError as e:
        _err(f"invalid pubkey: {e}", code=2)
    relays = parse_relays(args.relay) or DEFAULT_RELAYS
    nak_args = ["req", "-a", author]
    for k in args.kind or []:
        nak_args.extend(["-k", str(k)])
    if args.limit:
        nak_args.extend(["-l", str(args.limit)])
    if args.paginate:
        nak_args.append("--paginate")
    if args.auth:
        nak_args.append("--auth")
    nak_args.extend(relays)

    env = load_signing_env(args.nsec_file) if args.auth else None
    res = run_nak(nak_args, timeout=args.timeout, env=env)
    seen = {}
    for ev in parse_jsonl_events(res.stdout):
        seen[ev["id"]] = ev
    events = sorted(seen.values(), key=lambda e: (-int(e.get("created_at", 0)), e["id"]))

    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            for ev in events:
                fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
        print(f"[nostrctl: wrote {len(events)} unique events to {args.out}]", file=sys.stderr)
    elif args.json:
        print(json.dumps({"pubkey": author, "count": len(events), "events": events}, indent=1))
    else:
        for ev in events:
            print(json.dumps(ev, ensure_ascii=False))
    if res.returncode != 0 and not events:
        _err(res.stderr.strip() or f"nak req exited {res.returncode}", code=1)


def cmd_republish(args):
    events = read_events_file(args.file)
    if args.kind is not None:
        events = [e for e in events if e.get("kind") == args.kind]
    if args.d is not None:
        events = [
            e
            for e in events
            if any(t and t[0] == "d" and len(t) > 1 and t[1] == args.d for t in e.get("tags", []))
        ]
    if not events:
        _err("no matching signed events in file", code=2)
    relays = parse_relays(args.to)
    if not relays:
        _err("--to requires at least one relay", code=2)
    if args.dry_run:
        plan = {
            "dry_run": True,
            "republish_count": len(events),
            "ids": [e.get("id", "") for e in events],
            "relays": relays,
        }
        if args.json:
            print(json.dumps(plan, indent=1))
        else:
            print(f"[dry-run] would republish {len(events)} event(s) to {', '.join(relays)}")
        return
    payload = "\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n"
    res = run_nak(["event"] + relays, stdin_text=payload, timeout=args.timeout)
    if args.json:
        print(
            json.dumps(
                {
                    "republished": len(events),
                    "relays": relays,
                    "ok": res.returncode == 0,
                    "stderr": res.stderr.strip(),
                },
                indent=1,
            )
        )
    else:
        if res.stdout.strip():
            print(res.stdout.strip())
        if res.stderr.strip():
            print(res.stderr.strip(), file=sys.stderr)
    if res.returncode != 0:
        sys.exit(1)


def cmd_patch(args):
    events = read_events_file(args.file)
    matches = [e for e in events if e.get("kind") == args.kind]
    if args.d is not None:
        matches = [
            e
            for e in matches
            if any(t and t[0] == "d" and len(t) > 1 and t[1] == args.d for t in e.get("tags", []))
        ]
    if not matches:
        _err("no matching event found to patch", code=2)
    matches.sort(key=lambda e: int(e.get("created_at", 0)), reverse=True)
    ev = dict(matches[0])
    tags = [list(t) for t in ev.get("tags", [])]

    for spec in args.set_tag or []:
        if "=" not in spec:
            _err(f"invalid --set-tag {spec!r} (expected key=val[,val...])", code=2)
        key, raw_vals = spec.split("=", 1)
        vals = [v.strip() for v in raw_vals.split(",") if v.strip()]
        tags = [t for t in tags if not (t and t[0] == key)]
        tags.append([key] + vals)

    for spec in args.add_tag or []:
        if "=" not in spec:
            _err(f"invalid --add-tag {spec!r} (expected key=val[,val...])", code=2)
        key, raw_vals = spec.split("=", 1)
        vals = [v.strip() for v in raw_vals.split(",") if v.strip()]
        tags.append([key] + vals)

    unsigned = {
        "kind": ev["kind"],
        "created_at": int(time.time()),
        "tags": tags,
        "content": args.content if args.content is not None else ev.get("content", ""),
    }
    relays = parse_relays(args.publish_to)
    if args.dry_run:
        plan = {"dry_run": True, "event": unsigned, "publish_to": relays}
        if args.json:
            print(json.dumps(plan, indent=1))
        else:
            print(json.dumps(unsigned, ensure_ascii=False, indent=2))
            print(
                f"[dry-run] would sign and publish to {', '.join(relays) if relays else '(local sign only)'}",
                file=sys.stderr,
            )
        return
    env = load_signing_env(args.nsec_file)
    res = run_nak(
        ["event"] + relays,
        stdin_text=json.dumps(unsigned, ensure_ascii=False) + "\n",
        timeout=args.timeout,
        env=env,
    )
    if res.returncode != 0:
        _err(res.stderr.strip() or f"nak event exited {res.returncode}", code=1)
    if args.json:
        signed_events = parse_jsonl_events(res.stdout)
        print(
            json.dumps(
                {
                    "ok": True,
                    "published_to": relays,
                    "event": signed_events[0] if signed_events else unsigned,
                    "stderr": res.stderr.strip(),
                },
                indent=1,
            )
        )
    else:
        if res.stdout.strip():
            print(res.stdout.strip())
        if res.stderr.strip():
            print(res.stderr.strip(), file=sys.stderr)


def cmd_readback(args):
    relays = parse_relays(args.relays)
    if not relays:
        _err("--relays requires at least one relay", code=2)
    ids = [i.strip().lower() for i in args.ids if i.strip()]
    if not ids:
        _err("at least one event id is required", code=2)
    results = {}
    all_found = True
    for relay in relays:
        nak_args = ["req"]
        for eid in ids:
            nak_args.extend(["-i", eid])
        nak_args.append(relay)
        res = run_nak(nak_args, timeout=args.timeout, exit_on_timeout=False)
        found_ids = {e["id"].lower() for e in parse_jsonl_events(res.stdout)}
        per_id = {eid: (eid in found_ids) for eid in ids}
        results[relay] = per_id
        if not all(per_id.values()):
            all_found = False

    if args.json:
        print(json.dumps({"all_found": all_found, "results": results}, indent=1))
    else:
        for relay, per_id in results.items():
            for eid, ok in per_id.items():
                status = "FOUND" if ok else "MISSING"
                print(f"{status} {eid[:12]} {relay}")
    if not all_found:
        sys.exit(1)


def cmd_relay_list(args):
    relays = parse_relays(args.relays) or DEFAULT_RELAYS
    if not args.add and not args.remove:
        if not args.pubkey:
            _err("provide --pubkey to inspect a kind-10002 relay list", code=2)
        try:
            author = npub_to_hex(args.pubkey)
        except ValueError as e:
            _err(f"invalid pubkey: {e}", code=2)
        res = run_nak(["req", "-k", "10002", "-a", author, "-l", "5"] + relays, timeout=args.timeout)
        events = parse_jsonl_events(res.stdout)
        if not events:
            _err("no kind-10002 relay list found", code=1)
        latest = max(events, key=lambda e: int(e.get("created_at", 0)))
        entries = [
            {"url": t[1], "marker": t[2] if len(t) > 2 else "both"}
            for t in latest.get("tags", [])
            if len(t) >= 2 and t[0] == "r"
        ]
        if args.json:
            print(json.dumps({"pubkey": author, "created_at": latest["created_at"], "relays": entries}, indent=1))
        else:
            for item in entries:
                print(f"{item['url']} ({item['marker']})")
        return

    if not args.pubkey:
        _err("--pubkey is required when editing a relay list", code=2)
    try:
        author = npub_to_hex(args.pubkey)
    except ValueError as e:
        _err(f"invalid pubkey: {e}", code=2)
    if args.dry_run and not args.relays:
        events = []
    else:
        res = run_nak(["req", "-k", "10002", "-a", author, "-l", "5"] + relays, timeout=args.timeout)
        events = parse_jsonl_events(res.stdout)
    existing_tags = []
    if events:
        latest = max(events, key=lambda e: int(e.get("created_at", 0)))
        existing_tags = latest.get("tags", [])
    tags = _merge_relay_list_tags(existing_tags, add_specs=args.add, remove_urls=args.remove)
    unsigned = {"kind": 10002, "created_at": int(time.time()), "tags": tags, "content": ""}
    publish_relays = parse_relays(args.publish_to)
    if args.dry_run:
        plan = {"dry_run": True, "event": unsigned, "publish_to": publish_relays}
        if args.json:
            print(json.dumps(plan, indent=1))
        else:
            print(json.dumps(unsigned, ensure_ascii=False, indent=2))
            print(
                f"[dry-run] would sign kind-10002 and publish to "
                f"{', '.join(publish_relays) if publish_relays else '(local sign only)'}",
                file=sys.stderr,
            )
        return
    env = load_signing_env(args.nsec_file)
    res = run_nak(
        ["event"] + publish_relays,
        stdin_text=json.dumps(unsigned, ensure_ascii=False) + "\n",
        timeout=args.timeout,
        env=env,
    )
    if res.returncode != 0:
        _err(res.stderr.strip() or f"nak event exited {res.returncode}", code=1)
    if args.json:
        signed_events = parse_jsonl_events(res.stdout)
        print(
            json.dumps(
                {
                    "ok": True,
                    "published_to": publish_relays,
                    "event": signed_events[0] if signed_events else unsigned,
                    "stderr": res.stderr.strip(),
                },
                indent=1,
            )
        )
    elif res.stdout.strip():
        print(res.stdout.strip())


def _probe_one_nip11(url, timeout=15):
    http_url = url.replace("wss://", "https://", 1).replace("ws://", "http://", 1)
    if not http_url.startswith(("http://", "https://")):
        http_url = "https://" + http_url
    try:
        req = urllib.request.Request(
            http_url,
            headers={"Accept": "application/nostr+json", "User-Agent": UA},
        )
        with urllib.request.urlopen(req, timeout=timeout, context=SSL_CONTEXT) as r:
            body = r.read(1_000_000).decode("utf-8", "replace")
        try:
            doc = json.loads(body)
        except json.JSONDecodeError:
            return url, {"bucket": "BLOCKED/SPA", "error": "non-JSON body"}
        if not isinstance(doc, dict):
            return url, {"bucket": "BLOCKED/SPA", "error": "unexpected JSON type"}
        if "software" not in doc:
            return url, {
                "bucket": "NO SOFTWARE FIELD",
                "name": doc.get("name"),
                "version": doc.get("version"),
            }
        return url, {
            "bucket": "OK",
            "name": doc.get("name"),
            "software": doc.get("software"),
            "version": doc.get("version"),
            "supported_nips": doc.get("supported_nips", []),
        }
    except urllib.error.HTTPError as e:
        bucket = "HTTP-5xx" if 500 <= e.code < 600 else "BLOCKED/SPA"
        return url, {"bucket": bucket, "error": f"HTTP {e.code}"}
    except urllib.error.URLError as e:
        reason = str(e.reason)
        if isinstance(e.reason, socket.gaierror) or "nodename" in reason.lower():
            return url, {"bucket": "DEAD-DNS", "error": reason}
        if "timed out" in reason.lower():
            return url, {"bucket": "NIP-11 TIMEOUT", "error": reason}
        return url, {"bucket": "ERROR", "error": reason}
    except TimeoutError:
        return url, {"bucket": "NIP-11 TIMEOUT", "error": "timeout"}
    except Exception as e:
        return url, {"bucket": "ERROR", "error": f"{e.__class__.__name__}: {e}"}


def cmd_probe_nip11(args):
    relays = parse_relays(args.relays)
    if not relays:
        _err("provide at least one relay URL", code=2)
    results = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(10, len(relays))) as ex:
        for url, info in ex.map(lambda u: _probe_one_nip11(u, timeout=args.timeout), relays):
            results[url] = info
    if args.json:
        print(json.dumps(results, indent=1))
    else:
        for url, info in results.items():
            if info["bucket"] == "OK":
                print(f"OK  {url}  {info.get('software')} {info.get('version') or ''}".strip())
            else:
                print(f"{info['bucket']}  {url}  ({info.get('error', '')})")


def cmd_probe_health(args):
    relays = parse_relays(args.relays)
    if not relays:
        _err("provide at least one relay URL", code=2)
    results = {}
    for relay in relays:
        t0 = time.monotonic()
        res = run_nak(
            ["req", "-k", str(args.kind), "-l", "1", relay],
            timeout=args.timeout,
            exit_on_timeout=False,
        )
        ms = int((time.monotonic() - t0) * 1000)
        events = parse_jsonl_events(res.stdout)
        stderr = (res.stderr or "").strip()
        if res.returncode == 0 and (events or "CLOSED" not in stderr.upper()):
            status = "OK"
        elif "auth" in stderr.lower() or "restricted" in stderr.lower():
            status = "RESTRICTED"
        else:
            status = "FAIL"
        results[relay] = {
            "status": status,
            "events": len(events),
            "ms": ms,
            "note": stderr[:160],
        }
    if args.json:
        print(json.dumps(results, indent=1))
    else:
        for relay, info in results.items():
            print(f"{info['status']:<10} {info['ms']:>5}ms  events={info['events']}  {relay}")


def cmd_crawl(args):
    relay_file = args.relays_file or DEFAULT_CRAWL_RELAYS
    relays = parse_relays(args.relay)
    if not relays:
        try:
            with open(relay_file, encoding="utf-8") as fh:
                relays = [
                    line.strip()
                    for line in fh
                    if line.strip() and not line.startswith("#")
                ]
        except OSError as e:
            _err(f"cannot read relay list {relay_file}: {e.strerror or e}", code=2)

    seen = {}
    for relay in relays:
        res = run_nak(
            ["req", "-k", "30617", "--paginate", "-l", str(args.limit), relay],
            timeout=args.timeout,
            exit_on_timeout=False,
        )
        n = 0
        for ev in parse_jsonl_events(res.stdout):
            if ev.get("kind") != 30617:
                continue
            tags = ev.get("tags", [])
            name = ""
            for key in ("name", "d"):
                for t in tags:
                    if len(t) > 1 and t[0] == key and t[1]:
                        name = t[1]
                        break
                if name:
                    break
            key = (ev.get("pubkey", ""), (name or "?").lower())
            if key not in seen or int(ev.get("created_at", 0)) > int(seen[key].get("created_at", 0)):
                seen[key] = ev
            n += 1
        print(f"[crawl: {relay} -> {n} events]", file=sys.stderr)

    rows = sorted(seen.values(), key=lambda e: (-int(e.get("created_at", 0)), e.get("id", "")))
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            for ev in rows:
                fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
    if args.json:
        print(json.dumps({"unique": len(rows), "out": args.out}, indent=1))
    else:
        print(f"Crawled {len(rows)} unique kind-30617 announcements" + (f" -> {args.out}" if args.out else ""))


def verify_jsonl_file(path, per_spot=10):
    size = os.path.getsize(path)
    raw_lines = []
    with open(path, "rb") as fh:
        for _ in range(per_spot):
            line = fh.readline()
            if not line:
                break
            raw_lines.append(line)
        if size > 0:
            for frac in (0.25, 0.5, 0.75):
                fh.seek(int(size * frac))
                fh.readline()
                for _ in range(per_spot):
                    line = fh.readline()
                    if not line:
                        break
                    raw_lines.append(line)
    checked = 0
    bad = 0
    for raw in raw_lines:
        text = raw.decode("utf-8", "replace").strip()
        if not text.startswith("{"):
            continue
        try:
            ev = json.loads(text)
        except json.JSONDecodeError:
            bad += 1
            continue
        if not all(k in ev for k in ("id", "pubkey", "created_at", "kind", "tags", "content")):
            continue
        checked += 1
        if compute_event_id(ev) != ev["id"]:
            bad += 1
    return checked, bad


def cmd_verify_ids(args):
    if not os.path.isfile(args.file):
        _err(f"file not found: {args.file}", code=2)
    checked, bad = verify_jsonl_file(args.file, per_spot=args.samples)
    if args.json:
        print(json.dumps({"file": args.file, "checked": checked, "bad": bad, "ok": bad == 0}))
    else:
        print(f"checked={checked} bad={bad} ({'OK' if bad == 0 else 'MISMATCH'})")
    if bad > 0:
        sys.exit(1)


def _merge_relay_list_tags(existing_tags, add_specs=None, remove_urls=None):
    r_tags = []
    other_tags = []
    for t in existing_tags or []:
        if len(t) >= 2 and t[0] == "r":
            r_tags.append(list(t))
        else:
            other_tags.append(list(t))

    drop_set = {_normalize_relay_url(u) for u in (remove_urls or [])}
    r_tags = [t for t in r_tags if _normalize_relay_url(t[1]) not in drop_set]
    for spec in add_specs or []:
        parts = [p.strip() for p in spec.split(";", 1)]
        url = parts[0]
        marker = parts[1] if len(parts) > 1 and parts[1] else None
        norm_url = _normalize_relay_url(url)
        r_tags = [t for t in r_tags if _normalize_relay_url(t[1]) != norm_url]
        r_tags.append(["r", url, marker] if marker else ["r", url])
    return other_tags + r_tags


def _validate_blossom_verify_url(verify_url, server):
    srv = urllib.parse.urlsplit(server.rstrip("/"))
    got = urllib.parse.urlsplit(verify_url)
    if got.scheme != "https":
        raise ValueError(f"refusing non-https verify URL scheme: {got.scheme!r}")
    if not got.netloc or got.netloc.lower() != srv.netloc.lower():
        raise ValueError(
            f"refusing cross-host verify URL: {got.netloc!r} != {srv.netloc!r}"
        )
    return verify_url


def cmd_blossom_upload(args):
    if not os.path.isfile(args.file):
        _err(f"file not found: {args.file}", code=2)
    server = args.server.rstrip("/")
    srv_parsed = urllib.parse.urlsplit(server)
    if srv_parsed.scheme != "https" or not srv_parsed.netloc:
        _err(f"Blossom server must be an https:// URL (got {args.server!r})", code=2)
    with open(args.file, "rb") as fh:
        blob = fh.read()
    digest = hashlib.sha256(blob).hexdigest()
    if args.dry_run:
        plan = {
            "dry_run": True,
            "method": "PUT",
            "url": f"{server}/upload",
            "sha256": digest,
            "bytes": len(blob),
            "verify_url": f"{server}/{digest}",
        }
        if args.json:
            print(json.dumps(plan, indent=1))
        else:
            print(f"[dry-run] would PUT {len(blob)} bytes (sha256={digest}) to {server}/upload")
        return

    exp = str(int(time.time()) + 3600)
    env = load_signing_env(args.nsec_file)

    res = run_nak(
        [
            "event",
            "-k",
            "24242",
            "-c",
            f"Upload {os.path.basename(args.file)}",
            "-t",
            "t=upload",
            "-t",
            f"x={digest}",
            "-t",
            f"expiration={exp}",
        ],
        timeout=30,
        env=env,
    )
    if res.returncode != 0 or not res.stdout.strip():
        _err(res.stderr.strip() or "failed to sign kind-24242 auth event", code=1)
    # Standard base64 WITH '=' padding (BUD-11 servers reject unpadded base64url).
    token = base64.b64encode(res.stdout.strip().encode("utf-8")).decode("ascii")

    req = urllib.request.Request(
        f"{server}/upload",
        data=blob,
        method="PUT",
        headers={
            "Authorization": f"Nostr {token}",
            "Content-Type": "application/octet-stream",
            "User-Agent": UA,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=args.timeout, context=SSL_CONTEXT) as r:
            body = json.loads(r.read(1_000_000).decode("utf-8"))
    except Exception as e:
        _err(f"upload failed: {e}", code=1)

    if body.get("sha256") != digest:
        _err(f"server sha256 mismatch: expected {digest}, got {body.get('sha256')}", code=1)

    raw_verify_url = body.get("url") or f"{server}/{digest}"
    try:
        verify_url = _validate_blossom_verify_url(raw_verify_url, server)
    except ValueError as e:
        _err(f"unsafe verify URL from server: {e}", code=1)

    max_verify_bytes = len(blob) + 1
    try:
        vreq = urllib.request.Request(verify_url, headers={"User-Agent": UA})
        with urllib.request.urlopen(vreq, timeout=args.timeout, context=SSL_CONTEXT) as vr:
            h = hashlib.sha256()
            read_total = 0
            while True:
                chunk = vr.read(1 << 20)
                if not chunk:
                    break
                read_total += len(chunk)
                if read_total > max_verify_bytes:
                    _err(
                        f"round-trip GET response exceeded uploaded size ({len(blob)} bytes)",
                        code=1,
                    )
                h.update(chunk)
            got_hash = h.hexdigest()
    except Exception as e:
        _err(f"round-trip GET verification failed: {e}", code=1)

    if got_hash != digest:
        _err(f"round-trip hash mismatch: {digest} vs {got_hash}", code=1)

    if args.json:
        print(json.dumps({"sha256": digest, "url": verify_url, "verified": True}, indent=1))
    else:
        print(verify_url)


# ---------- CLI wiring ----------


ROOT_EXAMPLES = """Examples:
  nostrctl identity show --json
  nostrctl hex npub1...
  nostrctl fetch npub1... --kind 0 --relay wss://relay.primal.net
  nostrctl readback <event-id> --relays wss://relay.primal.net
  nostrctl probe nip11 wss://relay.ngit.dev wss://relay.primal.net
  nostrctl verify-ids events.jsonl

Environment:
  NOSTR_SECRET_KEY   Signing key (nsec/hex/bunker://) when --nsec-file is not passed
  XDG_CONFIG_HOME    Base config dir for saved identity (default: $HOME/.config)
"""

IDENTITY_EXAMPLES = """Examples:
  nostrctl identity show --json
  nostrctl identity init --generate --dry-run
  nostrctl identity init --nsec-file /path/to/0600.nsec
"""

IDENTITY_SHOW_EXAMPLES = """Examples:
  nostrctl identity show
  nostrctl identity show --json
"""

IDENTITY_INIT_EXAMPLES = """Examples:
  nostrctl identity init --generate --dry-run
  nostrctl identity init --generate
  nostrctl identity init --nsec-file /path/to/0600.nsec
  nostrctl identity init --bunker-file /path/to/0600.bunker --npub npub1...
"""

HEX_EXAMPLES = """Examples:
  nostrctl hex npub180cvv07tjdrrgpa0j7j7tmnyl2yr6yr7l8j4s3evf6u64th6gkwsyjh6w6
  nostrctl hex 3bf0c63fcb93463407af97a5e5ee64fa883d107ef9e558472c4eb9aaaefa459d --json
"""

FETCH_EXAMPLES = """Examples:
  nostrctl fetch npub1... --kind 0 --relay wss://relay.primal.net
  nostrctl fetch npub1... --kind 1 -n 20 --out notes.jsonl
  nostrctl fetch npub1... --kind 10002 --auth --nsec-file /path/to/0600.nsec
"""

REPUBLISH_EXAMPLES = """Examples:
  nostrctl republish events.jsonl --to wss://relay.ngit.dev --dry-run
  nostrctl republish events.jsonl --kind 30617 --d myrepo --to wss://gitnostr.com
"""

PATCH_EXAMPLES = """Examples:
  nostrctl patch event.jsonl --kind 30617 --d myrepo --set-tag maintainers=<hex> --dry-run --json
  nostrctl patch event.jsonl --kind 0 --content '{"name":"alice"}' --publish-to wss://relay.primal.net
"""

READBACK_EXAMPLES = """Examples:
  nostrctl readback <event-id> --relays wss://relay.primal.net wss://relay.snort.social
  nostrctl readback <id1> <id2> --relays wss://relay.ngit.dev --json
"""

RELAY_LIST_EXAMPLES = """Examples:
  nostrctl relay-list --pubkey npub1... --json
  nostrctl relay-list --pubkey npub1... --add 'wss://nos.lol;write' --dry-run --json
"""

PROBE_EXAMPLES = """Examples:
  nostrctl probe nip11 wss://relay.ngit.dev wss://relay.primal.net
  nostrctl probe health wss://relay.primal.net --json
"""

PROBE_NIP11_EXAMPLES = """Examples:
  nostrctl probe nip11 wss://relay.ngit.dev wss://relay.primal.net
  nostrctl probe nip11 wss://nos.lol --json
"""

PROBE_HEALTH_EXAMPLES = """Examples:
  nostrctl probe health wss://relay.primal.net wss://relay.snort.social
  nostrctl probe health wss://relay.ngit.dev --kind 30617 --json
"""

CRAWL_EXAMPLES = """Examples:
  nostrctl crawl --relay wss://relay.ngit.dev -n 50 --out repos.jsonl
  nostrctl crawl --relays-file relays.txt --json
"""

VERIFY_IDS_EXAMPLES = """Examples:
  nostrctl verify-ids events.jsonl
  nostrctl verify-ids events.jsonl --samples 25 --json
"""

BLOSSOM_UPLOAD_EXAMPLES = """Examples:
  nostrctl blossom-upload ./image.png https://blossom.example.com --dry-run --json
  nostrctl blossom-upload ./image.png https://blossom.example.com --nsec-file /path/to/0600.nsec
"""


def _add_debug_flag(parser):
    parser.add_argument("--debug", action="store_true", default=argparse.SUPPRESS)


def main(argv=None):
    global DEBUG
    ap = argparse.ArgumentParser(
        prog="nostrctl",
        description=__doc__.split("\n")[0],
        epilog=ROOT_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("-V", "--version", action="version", version=f"%(prog)s {VERSION}")
    ap.add_argument("--debug", action="store_true", help="log commands to stderr")
    sub = ap.add_subparsers(dest="cmd", required=True)

    id_p = sub.add_parser(
        "identity",
        help="inspect or initialize persistent agent identity",
        epilog=IDENTITY_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_debug_flag(id_p)
    id_sub = id_p.add_subparsers(dest="id_cmd", required=True)

    p = id_sub.add_parser(
        "show",
        help="show saved agent identity (public info only)",
        epilog=IDENTITY_SHOW_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_identity_show)

    p = id_sub.add_parser(
        "init",
        help="save agent identity after asking operator on first use",
        epilog=IDENTITY_INIT_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--generate", action="store_true", help="generate and save a new static keypair")
    mode.add_argument("--nsec-file", help="point to an operator-provided 0600 key file")
    mode.add_argument("--bunker-file", help="copy a 0600 file containing a bunker:// URI")
    p.add_argument("--npub", help="optional public npub to record alongside --bunker-file")
    p.add_argument("--force", action="store_true", help="overwrite an existing saved identity")
    p.add_argument("--dry-run", action="store_true", help="preview identity setup without writing files")
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_identity_init)

    p = sub.add_parser(
        "hex",
        help="convert npub <-> hex (offline stdlib bech32)",
        epilog=HEX_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("value", help="npub1... or 64-char hex pubkey")
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_hex)

    p = sub.add_parser(
        "fetch",
        help="fetch author events via nak req (stdin=DEVNULL)",
        epilog=FETCH_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("pubkey", help="npub or hex pubkey")
    p.add_argument("--relay", action="append", help="relay URL (repeatable or comma-separated)")
    p.add_argument("--kind", type=int, action="append", help="event kind (repeatable)")
    p.add_argument("-n", "--limit", type=int, default=50)
    p.add_argument("--paginate", action="store_true")
    p.add_argument("--auth", action="store_true")
    p.add_argument("--nsec-file", help="path to 0600 key file for --auth queries")
    p.add_argument("--out", help="write JSONL output to file")
    p.add_argument("--timeout", type=int, default=60)
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser(
        "republish",
        help="verbatim rebroadcast signed events via nak event",
        epilog=REPUBLISH_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("file", help="JSONL file of signed events")
    p.add_argument("--to", action="append", required=True, help="target relay(s)")
    p.add_argument("--kind", type=int, help="filter by kind")
    p.add_argument("--d", help="filter by d-tag")
    p.add_argument("--timeout", type=int, default=60)
    p.add_argument("--dry-run", action="store_true", help="preview matching events and relays without publishing")
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_republish)

    p = sub.add_parser(
        "patch",
        help="update tags on a replaceable event and re-sign via nak",
        epilog=PATCH_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("file", help="JSONL file containing the current event")
    p.add_argument("--kind", type=int, required=True)
    p.add_argument("--d", help="d-tag for addressable events")
    p.add_argument("--set-tag", action="append", help="replace tag: key=val[,val...]")
    p.add_argument("--add-tag", action="append", help="append tag: key=val[,val...]")
    p.add_argument("--content", help="override content string")
    p.add_argument("--publish-to", action="append", help="target relay(s) (omit for local sign)")
    p.add_argument("--nsec-file", help="path to 0600 key file for signing")
    p.add_argument("--timeout", type=int, default=60)
    p.add_argument("--dry-run", action="store_true", help="preview patched unsigned event without signing/publishing")
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_patch)

    p = sub.add_parser(
        "readback",
        help="verify event IDs exist on target relays",
        epilog=READBACK_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("ids", nargs="+", help="64-char hex event ID(s)")
    p.add_argument("--relays", action="append", required=True, help="relay URL(s)")
    p.add_argument("--timeout", type=int, default=45)
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_readback)

    p = sub.add_parser(
        "relay-list",
        help="inspect or edit NIP-65 kind-10002 relay lists",
        epilog=RELAY_LIST_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--pubkey", help="npub or hex pubkey")
    p.add_argument("--relays", action="append", help="read relay(s)")
    p.add_argument("--add", action="append", help="add relay: url[;read|write]")
    p.add_argument("--remove", action="append", help="remove relay URL")
    p.add_argument("--publish-to", action="append", help="target relay(s) for updated list")
    p.add_argument("--nsec-file", help="path to 0600 key file for signing")
    p.add_argument("--timeout", type=int, default=60)
    p.add_argument("--dry-run", action="store_true", help="preview updated kind-10002 without signing/publishing")
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_relay_list)

    probe_p = sub.add_parser(
        "probe",
        help="probe relay NIP-11 metadata or live health",
        epilog=PROBE_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_debug_flag(probe_p)
    probe_sub = probe_p.add_subparsers(dest="probe_cmd", required=True)

    p = probe_sub.add_parser(
        "nip11",
        help="HTTP NIP-11 software and failure-bucket probe",
        epilog=PROBE_NIP11_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("relays", nargs="+", help="relay URL(s) or hostnames")
    p.add_argument("--timeout", type=int, default=15)
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_probe_nip11)

    p = probe_sub.add_parser(
        "health",
        help="live nak req -l 1 relay reachability check",
        epilog=PROBE_HEALTH_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("relays", nargs="+", help="relay URL(s)")
    p.add_argument("--kind", type=int, default=1)
    p.add_argument("--timeout", type=int, default=20)
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_probe_health)

    p = sub.add_parser(
        "crawl",
        help="crawl NIP-34 kind-30617 announcements via nak",
        epilog=CRAWL_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--relay", action="append", help="relay URL (overrides seed file)")
    p.add_argument("--relays-file", help="path to relay list file")
    p.add_argument("-n", "--limit", type=int, default=500)
    p.add_argument("--timeout", type=int, default=90)
    p.add_argument("--out", help="write deduped JSONL to file")
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_crawl)

    p = sub.add_parser(
        "verify-ids",
        help="spot-check NIP-01 SHA-256 event IDs in JSONL",
        epilog=VERIFY_IDS_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("file", help="JSONL event file")
    p.add_argument("--samples", type=int, default=10, help="lines checked per spot (default 10)")
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_verify_ids)

    p = sub.add_parser(
        "blossom-upload",
        help="BUD-11 PUT /upload + GET hash verification",
        epilog=BLOSSOM_UPLOAD_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("file", help="local file to upload")
    p.add_argument("server", help="Blossom server base URL (https://...)")
    p.add_argument("--nsec-file", help="path to 0600 key file for signing")
    p.add_argument("--timeout", type=int, default=60)
    p.add_argument("--dry-run", action="store_true", help="preview upload request without signing or sending")
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_blossom_upload)

    args = ap.parse_args(argv)
    DEBUG = bool(getattr(args, "debug", False))
    args.func(args)


if __name__ == "__main__":
    main()
