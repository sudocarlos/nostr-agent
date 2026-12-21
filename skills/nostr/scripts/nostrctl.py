#!/usr/bin/env python3
"""nostrctl — consolidated stdlib + nak CLI for Nostr user and developer chores.

Subcommands:
  nostrctl identity show|init|set-operator|allow  inspect or configure persistent agent identity & allowlist
  nostrctl hex <npub|hex>                 convert npub <-> hex (BIP-173 bech32, offline)
  nostrctl fetch <npub|hex>               resilient nak req wrapper (stdin=DEVNULL, no --uniq)
  nostrctl watch ...                      stream or poll (--once) operator/allowlist notes & NIP-17 DMs
  nostrctl republish <file> --to R[,R]    verbatim signed-event rebroadcast via nak event
  nostrctl patch <file> ...               update tags on replaceable/addressable event + publish
  nostrctl readback <id...> --relays R    verify event IDs exist on target relays
  nostrctl relay-list ...                 inspect or edit NIP-65 kind-10002 relay lists
  nostrctl probe nip11 <relay...>         concurrent HTTP NIP-11 software & bucket classifier
  nostrctl probe health <relay...>        live nak req -l 1 relay reachability check
  nostrctl crawl ...                      kind-30617 crawl via nak + Python dedupe
  nostrctl verify-ids <file.jsonl>        NIP-01 SHA-256 canonical event-ID spot-check
  nostrctl blossom-upload <file> <url>    BUD-11 padded-base64 PUT /upload + GET hash verify
  nostrctl git list|show|pr|pr-update|issue|status|verify  NIP-34 triage, PR/issue publishing, and GRASP verification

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
import queue
import shlex
import shutil
import signal
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

VERSION = "0.3.0"
UA = f"nostrctl/{VERSION} (stdlib; nak-first)"
CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
DEFAULT_RELAYS = ["wss://relay.primal.net", "wss://relay.snort.social"]
DEFAULT_GRASP_RELAYS = ["wss://relay.ngit.dev", "wss://gitnostr.com"]
NIP34_STATUS_KINDS = {"open": 1630, "applied": 1631, "closed": 1632, "draft": 1633}
NIP34_KIND_TO_STATUS = {v: k for k, v in NIP34_STATUS_KINDS.items()}
GITANO_NSITE_BASE = "https://36j5hgdu9ox7cjssae4rk1mc9fqb1ibd6ibbmi9h1fzzr095skgitano.nsite.lol"
MAX_ALLOWLIST = 20
MAX_SEEN_IDS = 10000
MAX_THREAD_CONTEXT = 10
DM_LOOKBACK_SECONDS = 3 * 24 * 3600
SEEN_TTL_SECONDS = 7 * 24 * 3600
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


def _state_dir():
    root = os.environ.get("XDG_STATE_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "state"
    )
    return os.path.join(root, "nostr-agent")


def _watch_seen_path():
    return os.path.join(_state_dir(), "watch-seen.json")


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
    try:
        with open(meta_path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return None
    except PermissionError as e:
        _err(
            f"permission denied reading {meta_path} ({e.strerror or e}) — "
            "retry with home-config access outside sandbox",
            code=2,
        )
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
        key_path = saved.get("secret_file") or saved.get("nsec_file")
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


def _parse_pubkey_arg(val, label):
    try:
        return npub_to_hex(val)
    except ValueError as e:
        _err(f"invalid {label} {val!r}: {e}", code=2)


def _normalize_allowlist(values, exclude_hex=None):
    out = []
    seen = set()
    for raw in values or []:
        for part in str(raw).split(","):
            part = part.strip()
            if not part:
                continue
            pk = _parse_pubkey_arg(part, "allowlist pubkey")
            if pk == exclude_hex or pk in seen:
                continue
            seen.add(pk)
            out.append(pk)
    if len(out) > MAX_ALLOWLIST:
        _err(f"allowlist exceeds maximum of {MAX_ALLOWLIST} pubkeys (got {len(out)})", code=2)
    return out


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
        parts = [
            f"mode={safe.get('mode')}",
            f"npub={safe.get('npub') or '(bunker)'}",
            f"secret_file={safe.get('secret_file')}",
        ]
        if safe.get("operator_npub"):
            parts.append(f"operator={safe['operator_npub']}")
        if safe.get("allowlist"):
            parts.append(f"allowlist={len(safe['allowlist'])}")
        print(" ".join(parts))


def cmd_identity_init(args):
    existing = load_saved_identity()
    if existing and not args.force:
        _err(
            f"identity already saved ({existing.get('mode')} {existing.get('npub') or ''}) — "
            "pass --force only if the operator explicitly asked to replace it",
            code=2,
        )
    op_hex = _parse_pubkey_arg(args.operator, "--operator") if getattr(args, "operator", None) else None
    allow_hex = _normalize_allowlist(getattr(args, "allow", None), exclude_hex=op_hex)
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
        if op_hex:
            plan["operator"] = op_hex
            plan["operator_npub"] = hex_to_npub(op_hex)
        if allow_hex:
            plan["allowlist"] = allow_hex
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

    if op_hex:
        meta["operator"] = op_hex
        meta["operator_npub"] = hex_to_npub(op_hex)
    if allow_hex:
        meta["allowlist"] = allow_hex

    _write_secret_file(meta_path, json.dumps(meta, indent=2))
    if args.json:
        print(json.dumps(meta, indent=1))
    else:
        print(f"saved {meta['mode']} identity: {meta.get('npub') or '(bunker)'}")


def _require_saved_identity():
    saved = load_saved_identity()
    if not saved:
        _err("no saved identity — run `nostrctl identity init ...` first", code=2)
    return saved


def cmd_identity_set_operator(args):
    saved = _require_saved_identity()
    op_hex = _parse_pubkey_arg(args.pubkey, "operator pubkey")
    op_npub = hex_to_npub(op_hex)
    allow = [pk for pk in saved.get("allowlist", []) if pk != op_hex]
    updated = dict(saved)
    updated["operator"] = op_hex
    updated["operator_npub"] = op_npub
    if allow:
        updated["allowlist"] = allow
    elif "allowlist" in updated:
        updated["allowlist"] = []
    if args.dry_run:
        plan = {"dry_run": True, "operator": op_hex, "operator_npub": op_npub, "meta_path": _identity_meta_path()}
        print(json.dumps(plan, indent=1) if args.json else f"[dry-run] would set operator={op_npub}")
        return
    _write_secret_file(_identity_meta_path(), json.dumps(updated, indent=2))
    if args.json:
        print(json.dumps({"operator": op_hex, "operator_npub": op_npub}, indent=1))
    else:
        print(f"saved operator: {op_npub}")


def cmd_identity_allow(args):
    saved = _require_saved_identity()
    op_hex = saved.get("operator")
    allow = list(saved.get("allowlist", []))
    action = args.allow_cmd
    if action == "list":
        entries = [{"pubkey": pk, "npub": hex_to_npub(pk)} for pk in allow]
        if args.json:
            print(json.dumps({"operator": op_hex, "allowlist": entries, "max": MAX_ALLOWLIST}, indent=1))
        else:
            if not entries:
                print("(allowlist empty)")
            for e in entries:
                print(f"{e['npub']} ({e['pubkey']})")
        return
    pk = _parse_pubkey_arg(args.pubkey, "allowlist pubkey")
    if action == "add":
        if pk == op_hex:
            _err("pubkey is already the primary operator", code=2)
        if pk not in allow:
            if len(allow) >= MAX_ALLOWLIST:
                _err(f"allowlist already at maximum of {MAX_ALLOWLIST} pubkeys", code=2)
            allow.append(pk)
    elif action == "remove":
        if pk not in allow:
            _err(f"pubkey not in allowlist: {hex_to_npub(pk)}", code=2)
        allow = [x for x in allow if x != pk]
    updated = dict(saved)
    updated["allowlist"] = allow
    _write_secret_file(_identity_meta_path(), json.dumps(updated, indent=2))
    if args.json:
        print(json.dumps({"action": action, "pubkey": pk, "npub": hex_to_npub(pk), "count": len(allow)}, indent=1))
    else:
        print(f"{action}: {hex_to_npub(pk)} ({len(allow)}/{MAX_ALLOWLIST})")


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


# ---------- watch (hybrid stream / --once poller) ----------


def load_seen_ids(path, now=None):
    now = int(time.time()) if now is None else int(now)
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    cutoff = now - SEEN_TTL_SECONDS
    return {
        str(k): int(v)
        for k, v in raw.items()
        if isinstance(v, (int, float)) and int(v) >= cutoff
    }


def save_seen_ids(path, seen, now=None, max_entries=MAX_SEEN_IDS):
    now = int(time.time()) if now is None else int(now)
    cutoff = now - SEEN_TTL_SECONDS
    for k in [k for k, v in seen.items() if int(v) < cutoff]:
        del seen[k]
    if max_entries and len(seen) > max_entries:
        excess = len(seen) - max_entries
        for k, _ in sorted(seen.items(), key=lambda kv: int(kv[1]))[:excess]:
            del seen[k]
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, mode=0o700, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".watch-seen-", dir=parent)
    try:
        os.chmod(tmp_path, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(seen, fh, separators=(",", ":"))
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _check_rate_limit(buckets, sender_hex, limit, now, window=60):
    if limit <= 0:
        return True
    cutoff = now - window
    recent = [ts for ts in buckets.get(sender_hex, []) if ts >= cutoff]
    if len(recent) >= limit:
        buckets[sender_hex] = recent
        return False
    recent.append(now)
    buckets[sender_hex] = recent
    return True


def classify_sender(pubkey_hex, operator_hex, allowlist_hex, agent_hex=None):
    if not pubkey_hex:
        return None
    pk = pubkey_hex.lower()
    if agent_hex and pk == agent_hex.lower():
        return None
    if operator_hex and pk == operator_hex.lower():
        return "operator"
    if pk in {a.lower() for a in (allowlist_hex or [])}:
        return "allowlist"
    return None


def extract_thread_e_tags(tags):
    root_id = None
    ancestor_ids = []
    seen = set()
    for tag in tags or []:
        if not isinstance(tag, list) or len(tag) < 2 or tag[0] != "e":
            continue
        ev_id = str(tag[1]).strip().lower()
        if len(ev_id) != 64:
            continue
        try:
            bytes.fromhex(ev_id)
        except ValueError:
            continue
        marker = str(tag[3]).strip().lower() if len(tag) >= 4 else ""
        if marker == "root" and not root_id:
            root_id = ev_id
        if ev_id not in seen and len(ancestor_ids) < MAX_THREAD_CONTEXT:
            seen.add(ev_id)
            ancestor_ids.append(ev_id)
    if not root_id and ancestor_ids:
        root_id = ancestor_ids[0]
    return root_id, ancestor_ids


def fetch_note_thread(ancestor_ids, relays, timeout=15):
    if not ancestor_ids:
        return []
    cmd = ["req"]
    for ev_id in ancestor_ids[:MAX_THREAD_CONTEXT]:
        cmd += ["-i", ev_id]
    cmd += list(relays)
    res = run_nak(cmd, timeout=timeout, exit_on_timeout=False)
    if res.returncode != 0 or not res.stdout.strip():
        return []
    by_id = {}
    for ev in parse_jsonl_events(res.stdout):
        by_id[ev["id"]] = ev
    ordered = sorted(by_id.values(), key=lambda e: int(e.get("created_at", 0)))[-MAX_THREAD_CONTEXT:]
    out = []
    for ev in ordered:
        pk = ev.get("pubkey", "").lower()
        try:
            npub = hex_to_npub(pk) if len(pk) == 64 else pk
        except ValueError:
            npub = pk
        out.append({
            "id": ev["id"],
            "pubkey": pk,
            "npub": npub,
            "created_at": int(ev.get("created_at", 0)),
            "content": ev.get("content", ""),
        })
    return out


def normalize_watch_event(
    ev, event_type, trust, outer_id=None, reply_relays=None, thread_context=None, root_id=None
):
    pubkey = ev["pubkey"].lower()
    hint = {
        "mode": "nip17" if event_type == "dm" else "note",
        "to": pubkey,
        "reply_to": None if event_type == "dm" else ev["id"],
        "relays": list(reply_relays or []),
    }
    if event_type == "note" and root_id:
        hint["root_id"] = root_id
    return {
        "type": event_type,
        "id": outer_id or ev["id"],
        "rumor_id": ev["id"] if event_type == "dm" else None,
        "pubkey": pubkey,
        "npub": hex_to_npub(pubkey),
        "trust": trust,
        "created_at": int(ev.get("created_at", 0)),
        "kind": ev.get("kind"),
        "content": ev.get("content", ""),
        "tags": ev.get("tags", []),
        "thread_context": list(thread_context or []),
        "reply_hint": hint,
    }


def unwrap_gift_wrap(wrap_ev, env, timeout=20):
    res = run_nak(
        ["gift", "unwrap"],
        stdin_text=json.dumps(wrap_ev, separators=(",", ":")) + "\n",
        timeout=timeout,
        env=env,
        exit_on_timeout=False,
    )
    if res.returncode != 0 or not res.stdout.strip():
        _debug(f"gift unwrap failed for {wrap_ev.get('id', '?')}: {res.stderr.strip()}")
        return None
    events = parse_jsonl_events(res.stdout)
    return events[0] if events else None


def resolve_dm_relays(pubkey_hex, fallback_relays, timeout=20):
    res = run_nak(
        ["req", "-k", "10050", "-a", pubkey_hex, "-l", "1"] + list(fallback_relays),
        timeout=timeout,
        exit_on_timeout=False,
    )
    relays = []
    if res.returncode == 0:
        events = parse_jsonl_events(res.stdout)
        if events:
            latest = max(events, key=lambda e: e.get("created_at", 0))
            for tag in latest.get("tags", []):
                if isinstance(tag, list) and len(tag) >= 2 and tag[0] == "relay":
                    url = _normalize_relay_url(tag[1])
                    if url.startswith(("ws://", "wss://")) and url not in relays:
                        relays.append(url)
    return relays or list(fallback_relays)


def dispatch_event(payload, on_event_cmd, timeout=120):
    encoded = json.dumps(payload, ensure_ascii=False) + "\n"
    if not on_event_cmd:
        sys.stdout.write(encoded)
        sys.stdout.flush()
        return True
    argv = shlex.split(on_event_cmd)
    if not argv:
        _err("--on-event command cannot be empty", code=2)
    child_env = os.environ.copy()
    child_env["NOSTR_EVENT_TYPE"] = str(payload["type"])
    child_env["NOSTR_EVENT_ID"] = str(payload["id"])
    child_env["NOSTR_EVENT_PUBKEY"] = str(payload["pubkey"])
    child_env["NOSTR_EVENT_TRUST"] = str(payload["trust"])
    child_env["NOSTR_EVENT_KIND"] = str(payload["kind"])
    try:
        proc = subprocess.run(
            argv,
            input=encoded,
            text=True,
            env=child_env,
            timeout=timeout,
        )
        if proc.returncode != 0:
            print(
                f"[nostrctl: --on-event exited {proc.returncode} for {payload['id']}]",
                file=sys.stderr,
            )
            return False
        return True
    except subprocess.TimeoutExpired:
        print(
            f"[nostrctl: --on-event timed out after {timeout}s for {payload['id']}]",
            file=sys.stderr,
        )
        return False
    except OSError as e:
        print(f"[nostrctl: --on-event failed to start: {e}]", file=sys.stderr)
        return False


def _resolve_agent_pubkey(saved, env):
    if saved and saved.get("pubkey"):
        return saved["pubkey"].lower()
    if saved and saved.get("npub"):
        try:
            return npub_to_hex(saved["npub"])
        except ValueError:
            pass
    if env and env.get("NOSTR_SECRET_KEY"):
        pub = run_nak(["key", "public"], stdin_text=env["NOSTR_SECRET_KEY"] + "\n", timeout=15)
        if pub.returncode == 0 and pub.stdout.strip():
            return pub.stdout.strip().splitlines()[0].strip().lower()
    return None


def _build_notes_nak_args(senders, agent_hex, all_notes, since_ts, relays, stream):
    cmd = ["req"]
    if stream:
        cmd.append("--stream")
    cmd += ["-k", "1"]
    for pk in senders:
        cmd += ["-a", pk]
    if not all_notes and agent_hex:
        cmd += ["-p", agent_hex]
    if since_ts is not None:
        cmd += ["-s", str(int(since_ts))]
    cmd += list(relays)
    return cmd


def _build_dms_nak_args(agent_hex, since_ts, relays, stream):
    cmd = ["req"]
    if stream:
        cmd.append("--stream")
    cmd += ["-k", "1059", "-p", agent_hex, "-s", str(int(since_ts))]
    cmd += list(relays)
    return cmd


def cmd_watch(args):
    saved = load_saved_identity()
    op_hex = (
        _parse_pubkey_arg(args.operator, "--operator")
        if args.operator
        else (saved.get("operator") if saved else None)
    )
    saved_allow = list(saved.get("allowlist", [])) if saved else []
    cli_allow = _normalize_allowlist(args.allow, exclude_hex=op_hex) if args.allow else []
    allow_hex = _normalize_allowlist(saved_allow + cli_allow, exclude_hex=op_hex)
    senders = ([op_hex] if op_hex else []) + allow_hex
    if not senders:
        _err(
            "no operator or allowlist configured — pass --operator <npub> or run "
            "`nostrctl identity set-operator <npub>`",
            code=2,
        )

    kinds = {k.strip().lower() for k in (args.kinds or "notes,dms").split(",") if k.strip()}
    if not kinds or not kinds.issubset({"notes", "dms"}):
        _err("--kinds must be a comma-separated subset of: notes,dms", code=2)

    sign_env = None
    if not args.dry_run:
        if "dms" in kinds:
            sign_env = load_signing_env(args.nsec_file)
        elif args.nsec_file or os.environ.get("NOSTR_SECRET_KEY"):
            sign_env = load_signing_env(args.nsec_file)

    agent_hex = _resolve_agent_pubkey(saved, sign_env)
    if "dms" in kinds and not agent_hex:
        _err("cannot determine agent pubkey for DM watching; run `nostrctl identity init`", code=2)
    if "notes" in kinds and not args.all_notes and not agent_hex:
        _err(
            "cannot determine agent pubkey for mentions-only note watching; "
            "run `nostrctl identity init` or pass --all-notes",
            code=2,
        )

    notes_relays = parse_relays(args.relay) or list(DEFAULT_RELAYS)
    dm_relays = (
        parse_relays(args.dm_relay)
        if args.dm_relay
        else (resolve_dm_relays(agent_hex, notes_relays) if ("dms" in kinds and not args.dry_run) else list(notes_relays))
    )
    seen_path = args.state_file or _watch_seen_path()
    now_ts = int(time.time())
    stream = not args.once

    if args.dry_run:
        plan = {
            "dry_run": True,
            "mode": "stream" if stream else "once",
            "kinds": sorted(kinds),
            "mentions_only": not args.all_notes,
            "agent_pubkey": agent_hex,
            "operator": op_hex,
            "allowlist": allow_hex,
            "notes_relays": notes_relays if "notes" in kinds else [],
            "dm_relays": dm_relays if "dms" in kinds else [],
            "state_file": seen_path,
            "on_event": args.on_event,
            "ack_on_success": bool(args.ack_on_success),
            "backfill": bool(args.backfill),
            "rate_limit": args.rate_limit,
        }
        print(json.dumps(plan, indent=1))
        return

    first_run = not os.path.isfile(seen_path)
    seen = load_seen_ids(seen_path, now=now_ts)
    nak_bin = find_nak()

    # Cold-start: seed existing 3-day DM wraps without triggering callbacks unless --backfill
    if first_run and not args.backfill and "dms" in kinds:
        seed_args = _build_dms_nak_args(agent_hex, now_ts - DM_LOOKBACK_SECONDS, dm_relays, stream=False)
        res = run_nak(seed_args, timeout=30, exit_on_timeout=False)
        for ev in parse_jsonl_events(res.stdout):
            seen[ev["id"]] = now_ts
        save_seen_ids(seen_path, seen)

    ev_queue = queue.Queue()
    stop_event = threading.Event()
    procs_lock = threading.Lock()
    active_procs = []

    def _terminate_procs():
        with procs_lock:
            for p in list(active_procs):
                try:
                    p.terminate()
                except OSError:
                    pass

    def _on_signal(_signum, _frame):
        stop_event.set()
        _terminate_procs()

    prev_int = signal.signal(signal.SIGINT, _on_signal)
    prev_term = signal.signal(signal.SIGTERM, _on_signal)

    def _reader(source_type, build_args_fn):
        backoff = 2
        while not stop_event.is_set():
            cmd = [nak_bin] + build_args_fn()
            _debug("WATCH " + " ".join(cmd))
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=None if DEBUG else subprocess.DEVNULL,
                    text=True,
                    bufsize=1,
                )
            except OSError as e:
                print(f"[nostrctl: watch {source_type} failed to spawn nak: {e}]", file=sys.stderr)
                if not stream:
                    break
                stop_event.wait(backoff)
                backoff = min(backoff * 2, 60)
                continue

            with procs_lock:
                active_procs.append(proc)
            try:
                assert proc.stdout is not None
                for raw_line in proc.stdout:
                    if stop_event.is_set():
                        break
                    line = raw_line.strip()
                    if not line.startswith("{"):
                        continue
                    try:
                        ev = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(ev, dict) and "id" in ev and "kind" in ev:
                        backoff = 2
                        ev_queue.put((source_type, ev))
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            finally:
                with procs_lock:
                    if proc in active_procs:
                        active_procs.remove(proc)

            if not stream or stop_event.is_set():
                break
            _debug(f"watch {source_type} exited rc={proc.returncode}; reconnecting in {backoff}s")
            stop_event.wait(backoff)
            backoff = min(backoff * 2, 60)

        ev_queue.put(("__done__", source_type))

    threads = []
    last_note_ts = [(now_ts - DM_LOOKBACK_SECONDS) if args.backfill else now_ts]
    dm_relay_cache = {}
    dm_history = {}
    rate_buckets = {}
    if "notes" in kinds:
        t = threading.Thread(
            target=_reader,
            args=(
                "note",
                lambda: _build_notes_nak_args(
                    senders, agent_hex, args.all_notes, last_note_ts[0], notes_relays, stream
                ),
            ),
            daemon=True,
        )
        threads.append(t)
    if "dms" in kinds:
        t = threading.Thread(
            target=_reader,
            args=(
                "dm",
                lambda: _build_dms_nak_args(
                    agent_hex, int(time.time()) - DM_LOOKBACK_SECONDS, dm_relays, stream
                ),
            ),
            daemon=True,
        )
        threads.append(t)

    for t in threads:
        t.start()

    remaining_readers = len(threads)
    try:
        while remaining_readers > 0 and not stop_event.is_set():
            try:
                item = ev_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            source_type, ev = item
            if source_type == "__done__":
                remaining_readers -= 1
                continue

            outer_id = ev["id"]
            if outer_id in seen:
                continue

            now_ev = int(time.time())
            if source_type == "dm":
                rumor = unwrap_gift_wrap(ev, sign_env)
                if not rumor:
                    seen[outer_id] = now_ev
                    save_seen_ids(seen_path, seen)
                    continue
                trust = classify_sender(rumor.get("pubkey"), op_hex, allow_hex, agent_hex=agent_hex)
                if not trust:
                    seen[outer_id] = now_ev
                    save_seen_ids(seen_path, seen)
                    continue
                cached = dm_relay_cache.get(rumor["pubkey"])
                if cached and (now_ev - cached[1]) < 3600:
                    reply_relays = cached[0]
                else:
                    reply_relays = resolve_dm_relays(rumor["pubkey"], dm_relays)
                    dm_relay_cache[rumor["pubkey"]] = (reply_relays, now_ev)
                peer_hist = list(dm_history.get(rumor["pubkey"], []))
                payload = normalize_watch_event(
                    rumor,
                    "dm",
                    trust,
                    outer_id=outer_id,
                    reply_relays=reply_relays,
                    thread_context=peer_hist,
                )
                hist_entry = {
                    "id": rumor["id"],
                    "pubkey": payload["pubkey"],
                    "npub": payload["npub"],
                    "created_at": payload["created_at"],
                    "content": payload["content"],
                }
                dm_history[rumor["pubkey"]] = (peer_hist + [hist_entry])[-MAX_THREAD_CONTEXT:]
            else:
                trust = classify_sender(ev.get("pubkey"), op_hex, allow_hex, agent_hex=agent_hex)
                if not trust:
                    continue
                ev_ts = int(ev.get("created_at", 0))
                if ev_ts > last_note_ts[0]:
                    last_note_ts[0] = ev_ts
                root_id, ancestor_ids = extract_thread_e_tags(ev.get("tags", []))
                thread_ctx = fetch_note_thread(ancestor_ids, notes_relays)
                payload = normalize_watch_event(
                    ev,
                    "note",
                    trust,
                    reply_relays=notes_relays,
                    thread_context=thread_ctx,
                    root_id=root_id,
                )

            if not _check_rate_limit(rate_buckets, payload["pubkey"], args.rate_limit, now_ev):
                seen[outer_id] = now_ev
                save_seen_ids(seen_path, seen, now=now_ev)
                print(
                    f"[nostrctl: rate-limited {payload['trust']} {payload['npub']} "
                    f"({args.rate_limit}/min); skipped {outer_id}]",
                    file=sys.stderr,
                )
                continue

            if not args.ack_on_success:
                seen[outer_id] = now_ev
                save_seen_ids(seen_path, seen, now=now_ev)

            ok = dispatch_event(payload, args.on_event, timeout=args.timeout)
            if args.ack_on_success and ok:
                seen[outer_id] = now_ev
                save_seen_ids(seen_path, seen, now=now_ev)
    finally:
        stop_event.set()
        _terminate_procs()
        signal.signal(signal.SIGINT, prev_int)
        signal.signal(signal.SIGTERM, prev_term)


def cmd_reply(args):
    to_hex = _parse_pubkey_arg(args.to, "--to")
    message = sys.stdin.read() if args.message == "-" else args.message
    if not message or not message.strip():
        _err("reply message cannot be empty", code=2)

    saved = load_saved_identity() if not args.dry_run else None
    sign_env = None if args.dry_run else load_signing_env(args.nsec_file)
    agent_hex = _resolve_agent_pubkey(saved, sign_env) if not args.dry_run else None

    relays = parse_relays(args.relay)
    if not relays:
        if args.mode == "nip17" and not args.dry_run:
            relays = resolve_dm_relays(to_hex, DEFAULT_RELAYS)
        else:
            relays = list(DEFAULT_RELAYS)

    if args.mode == "note" and not args.reply_to:
        _err("--reply-to <event-id> is required for --mode note", code=2)

    if args.dry_run:
        plan = {
            "dry_run": True,
            "mode": args.mode,
            "to": to_hex,
            "to_npub": hex_to_npub(to_hex),
            "reply_to": args.reply_to,
            "root": args.root,
            "relays": relays,
            "message_len": len(message),
        }
        print(json.dumps(plan, indent=1) if args.json else f"[dry-run] would send {args.mode} reply to {hex_to_npub(to_hex)} via {', '.join(relays)}")
        return

    if args.mode == "nip17":
        if not agent_hex:
            _err("cannot determine agent pubkey for NIP-17 reply", code=2)
        rumor = {
            "kind": 14,
            "pubkey": agent_hex,
            "created_at": int(time.time()),
            "tags": [["p", to_hex]],
            "content": message,
        }
        wrap = run_nak(
            ["gift", "wrap", "-p", to_hex],
            stdin_text=json.dumps(rumor, ensure_ascii=False) + "\n",
            timeout=args.timeout,
            env=sign_env,
        )
        if wrap.returncode != 0 or not wrap.stdout.strip():
            _err(wrap.stderr.strip() or "nak gift wrap failed", code=1)
        wrapped_events = parse_jsonl_events(wrap.stdout)
        if not wrapped_events or wrapped_events[0].get("kind") != 1059:
            _err("nak gift wrap did not produce a kind-1059 event", code=1)
        wrapped_ev = wrapped_events[0]
        pub = run_nak(
            ["event", "--auth"] + relays,
            stdin_text=json.dumps(wrapped_ev, separators=(",", ":"), ensure_ascii=False) + "\n",
            timeout=args.timeout,
            env=sign_env,
        )
        if pub.returncode != 0:
            _err(pub.stderr.strip() or "failed to publish NIP-17 gift wrap", code=1)
        result = {"mode": "nip17", "id": wrapped_ev["id"], "to": to_hex, "relays": relays}
    else:
        ev_args = ["event", "-k", "1"]
        if args.root and args.root.lower() != args.reply_to.lower():
            ev_args += ["-t", f"e={args.root.lower()};;root", "-t", f"e={args.reply_to.lower()};;reply"]
        else:
            ev_args += ["-t", f"e={args.reply_to.lower()};;root"]
        ev_args += ["-p", to_hex, "-c", message, "--auth"] + relays
        pub = run_nak(ev_args, timeout=args.timeout, env=sign_env)
        if pub.returncode != 0:
            _err(pub.stderr.strip() or "failed to publish kind-1 reply", code=1)
        published = parse_jsonl_events(pub.stdout)
        ev_id = published[0]["id"] if published else ""
        result = {
            "mode": "note",
            "id": ev_id,
            "to": to_hex,
            "reply_to": args.reply_to,
            "root": args.root,
            "relays": relays,
        }

    if args.json:
        print(json.dumps(result, indent=1))
    else:
        print(f"sent {result['mode']} reply id={result['id']} relays={','.join(relays)}")


# ---------- NIP-34 git helpers (list, show, pr, pr-update, issue, status, verify) ----------


def _is_hex(value, min_len=8, max_len=64):
    if not isinstance(value, str) or not (min_len <= len(value) <= max_len):
        return False
    try:
        int(value, 16)
        return True
    except ValueError:
        return False


def _is_hex64(value):
    return _is_hex(value, 64, 64)


def parse_repo_atag(atag):
    raw = (atag or "").strip()
    parts = raw.split(":", 2)
    if len(parts) != 3 or parts[0] != "30617" or not parts[2]:
        raise ValueError("repo coordinate must be 30617:<owner-hex-or-npub>:<repo>")
    owner_hex = npub_to_hex(parts[1])
    repo_id = parts[2]
    return owner_hex, repo_id, f"30617:{owner_hex}:{repo_id}"


def parse_repo_remote_url(url):
    raw = (url or "").strip()
    if not raw:
        raise ValueError("empty git remote URL")
    if raw.startswith("nostr://"):
        rest = raw[len("nostr://") :].strip("/")
        parts = [p for p in rest.split("/") if p]
        if len(parts) < 2:
            raise ValueError(f"cannot parse nostr:// remote URL: {url!r}")
        owner_hex = npub_to_hex(parts[0])
        repo_id = parts[-1]
        if repo_id.endswith(".git"):
            repo_id = repo_id[:-4]
        if not repo_id:
            raise ValueError(f"missing repo name in remote URL: {url!r}")
        return owner_hex, repo_id, f"30617:{owner_hex}:{repo_id}"
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        segs = [s for s in parsed.path.split("/") if s]
        for idx, seg in enumerate(segs[:-1]):
            if seg.lower().startswith("npub1"):
                owner_hex = npub_to_hex(seg)
                repo_id = segs[idx + 1]
                if repo_id.endswith(".git"):
                    repo_id = repo_id[:-4]
                if repo_id:
                    return owner_hex, repo_id, f"30617:{owner_hex}:{repo_id}"
    raise ValueError(f"cannot extract NIP-34 repo coordinate from remote URL: {url!r}")


def _git_run(git_args, cwd=None, timeout=45):
    git_bin = shutil.which("git")
    if not git_bin:
        _err("git not found on PATH", code=2)
    cmd = [git_bin] + list(git_args)
    _debug("GIT " + " ".join(cmd))
    try:
        return subprocess.run(
            cmd,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", f"git timed out after {timeout}s")
    except OSError as e:
        _err(f"failed to run git: {e}", code=1)


def _resolve_repo_coord(repo_arg, cwd=None):
    if repo_arg:
        return parse_repo_atag(repo_arg)
    res = _git_run(["remote", "get-url", "origin"], cwd=cwd, timeout=15)
    if res.returncode != 0 or not res.stdout.strip():
        raise ValueError("pass --repo 30617:<owner>:<repo> or run inside a repo with a NIP-34 origin remote")
    return parse_repo_remote_url(res.stdout.strip())


def _read_body_arg(body, body_file):
    if body is not None and body_file:
        _err("pass either --body or --body-file, not both", code=2)
    if body_file:
        try:
            with open(body_file, encoding="utf-8") as fh:
                return fh.read()
        except OSError as e:
            _err(f"cannot read --body-file {body_file}: {e.strerror or e}", code=2)
    return body or ""


def _parse_clones(raw_list):
    out = []
    for item in raw_list or []:
        for part in str(item).split(","):
            url = part.strip()
            if url and url not in out:
                out.append(url)
    return out


def _resolve_local_git_pr_refs(cwd=None, branch=None, tip=None, merge_base=None):
    if not branch:
        br = _git_run(["rev-parse", "--abbrev-ref", "HEAD"], cwd=cwd, timeout=15)
        if br.returncode == 0:
            name = br.stdout.strip()
            if name and name != "HEAD":
                branch = name
    if not tip:
        ref = branch or "HEAD"
        tp = _git_run(["rev-parse", ref], cwd=cwd, timeout=15)
        if tp.returncode != 0 or not tp.stdout.strip():
            raise ValueError(f"could not resolve git tip SHA (pass --tip): {tp.stderr.strip()}")
        tip = tp.stdout.strip()
    if not merge_base:
        for base_ref in ("origin/HEAD", "origin/main", "origin/master", "main", "master"):
            mb = _git_run(["merge-base", tip, base_ref], cwd=cwd, timeout=15)
            if mb.returncode == 0 and mb.stdout.strip():
                merge_base = mb.stdout.strip()
                break
    return branch, tip, merge_base


def _publish_and_readback(unsigned, relays, sign_env, expected_kind, timeout=45, auth=True):
    ev_cmd = ["event"]
    if auth:
        ev_cmd.append("--auth")
    ev_cmd.extend(relays)
    pub = run_nak(
        ev_cmd,
        stdin_text=json.dumps(unsigned, separators=(",", ":"), ensure_ascii=False) + "\n",
        timeout=timeout,
        env=sign_env,
    )
    if pub.returncode != 0:
        _err(pub.stderr.strip() or f"failed to publish kind-{expected_kind} event", code=1)
    published = parse_jsonl_events(pub.stdout)
    if not published or published[0].get("kind") != expected_kind:
        _err(f"nak event did not return a signed kind-{expected_kind} event", code=1)
    ev = published[0]
    ev_id = ev["id"]

    readback = {}
    missing_relays = []
    for relay in relays:
        rb = run_nak(["req", "-i", ev_id, relay], timeout=timeout, exit_on_timeout=False)
        found = any(e.get("id") == ev_id for e in parse_jsonl_events(rb.stdout))
        readback[relay] = found
        if not found:
            missing_relays.append(relay)
    return ev, readback, missing_relays


def _push_and_verify_grasp(tip, ref_name, clone_urls, cwd=None, timeout=60):
    results = []
    all_ok = bool(clone_urls)
    for url in clone_urls:
        push_res = _git_run(["push", url, f"{tip}:{ref_name}"], cwd=cwd, timeout=timeout)
        if push_res.returncode != 0:
            results.append({
                "url": url,
                "ref": ref_name,
                "pushed": False,
                "verified": False,
                "error": push_res.stderr.strip() or f"git push exited {push_res.returncode}",
            })
            all_ok = False
            continue
        ls_res = _git_run(["ls-remote", url, ref_name], cwd=cwd, timeout=timeout)
        refs = parse_git_ls_remote(ls_res.stdout) if ls_res.returncode == 0 else {}
        actual = refs.get(ref_name)
        verified = actual == tip
        entry = {
            "url": url,
            "ref": ref_name,
            "pushed": True,
            "verified": verified,
            "actual": actual,
        }
        if not verified:
            entry["error"] = ls_res.stderr.strip() or f"expected {tip}, got {actual!r}"
            all_ok = False
        results.append(entry)
    return results, all_ok


def repo_viewer_urls(owner_hex, repo_id):
    npub = hex_to_npub(owner_hex)
    quoted = urllib.parse.quote(repo_id, safe="")
    return {
        "gitano": f"{GITANO_NSITE_BASE}/{npub}/{quoted}",
        "gitworkshop": f"https://gitworkshop.dev/{npub}/{quoted}",
        "viewsource": f"https://viewsource.win/{npub}/{quoted}",
    }


def extract_repo_meta(event):
    tags = event.get("tags", []) if isinstance(event, dict) else []
    owner_hex = (event.get("pubkey") or "").lower()
    relays = []
    clones = []
    maintainers = set()
    if _is_hex64(owner_hex):
        maintainers.add(owner_hex)
    name = ""
    description = ""
    euc = ""
    for t in tags:
        if not isinstance(t, list) or len(t) < 2:
            continue
        k = t[0]
        if k == "relays":
            for r in t[1:]:
                if isinstance(r, str) and r.strip():
                    norm = _normalize_relay_url(r)
                    if norm.startswith(("ws://", "wss://")) and norm not in relays:
                        relays.append(norm)
        elif k == "clone":
            for c in t[1:]:
                if isinstance(c, str) and c.strip() and c.strip() not in clones:
                    clones.append(c.strip())
        elif k == "maintainers":
            for m in t[1:]:
                if isinstance(m, str) and _is_hex64(m.strip()):
                    maintainers.add(m.strip().lower())
        elif k == "name" and not name:
            name = t[1]
        elif k == "d" and not name:
            name = t[1]
        elif k == "description" and not description:
            description = t[1]
        elif k == "r" and len(t) >= 3 and t[2] == "euc" and not euc:
            euc = t[1]
    return {
        "name": name,
        "description": description,
        "relays": relays,
        "clones": clones,
        "maintainers": sorted(maintainers),
        "euc": euc,
    }


def _first_tag_val(tags, key):
    for t in tags or []:
        if isinstance(t, list) and len(t) >= 2 and t[0] == key and isinstance(t[1], str):
            return t[1]
    return ""


def _status_target_root(tags):
    fallback = ""
    for t in tags or []:
        if not isinstance(t, list) or len(t) < 2 or t[0] != "e":
            continue
        ev_id = (t[1] or "").lower()
        if not _is_hex64(ev_id):
            continue
        marker = t[3] if len(t) >= 4 else ""
        if marker == "root":
            return ev_id
        if not fallback:
            fallback = ev_id
    return fallback


def reconcile_nip34_items(events, owner_hex, maintainers=None):
    auth_maintainers = {owner_hex.lower()}
    for m in maintainers or []:
        if _is_hex64(m):
            auth_maintainers.add(m.lower())

    by_id = {}
    for ev in events or []:
        ev_id = (ev.get("id") or "").lower()
        if _is_hex64(ev_id):
            by_id[ev_id] = ev

    patch_ids = {eid for eid, ev in by_id.items() if ev.get("kind") == 1617}
    roots = {}
    for eid, ev in by_id.items():
        kind = ev.get("kind")
        if kind not in (1617, 1618, 1621):
            continue
        tags = ev.get("tags", [])
        if kind == 1617:
            is_reply_patch = any(
                isinstance(t, list)
                and len(t) >= 2
                and t[0] == "e"
                and (t[1] or "").lower() in patch_ids
                and (t[1] or "").lower() != eid
                for t in tags
            )
            if is_reply_patch:
                continue
        item_type = {1617: "patch", 1618: "pr", 1621: "issue"}[kind]
        subject = _first_tag_val(tags, "subject")
        if not subject and kind == 1617:
            for line in (ev.get("content") or "").splitlines()[:20]:
                if line.lower().startswith("subject:"):
                    subject = line.split(":", 1)[1].strip()[:100]
                    break
        if not subject:
            first_line = (ev.get("content") or "").strip().splitlines()
            subject = first_line[0][:100] if first_line else "(untitled)"
        labels = [
            t[1]
            for t in tags
            if isinstance(t, list) and len(t) >= 2 and t[0] == "t" and t[1]
        ]
        roots[eid] = {
            "id": eid,
            "kind": kind,
            "type": item_type,
            "subject": subject,
            "pubkey": (ev.get("pubkey") or "").lower(),
            "created_at": int(ev.get("created_at", 0)),
            "status": "open",
            "status_event_id": None,
            "status_updated_at": int(ev.get("created_at", 0)),
            "latest_tip": _first_tag_val(tags, "c") if kind == 1618 else None,
            "labels": labels,
        }

    # Apply kind-1619 PR updates from PR author or authorized maintainer
    pr_update_ts = {}
    for eid, ev in by_id.items():
        if ev.get("kind") != 1619:
            continue
        tags = ev.get("tags", [])
        root_id = (_first_tag_val(tags, "E") or _status_target_root(tags)).lower()
        if root_id not in roots or roots[root_id]["kind"] != 1618:
            continue
        author = (ev.get("pubkey") or "").lower()
        if author != roots[root_id]["pubkey"] and author not in auth_maintainers:
            continue
        tip = _first_tag_val(tags, "c")
        ts = (int(ev.get("created_at", 0)), eid)
        if tip and ts > pr_update_ts.get(root_id, (-1, "")):
            pr_update_ts[root_id] = ts
            roots[root_id]["latest_tip"] = tip

    # Reconcile latest authorized status event (1630-1633) per root
    status_rank = {}
    for eid, ev in by_id.items():
        kind = ev.get("kind")
        if kind not in NIP34_KIND_TO_STATUS:
            continue
        root_id = _status_target_root(ev.get("tags", []))
        if root_id not in roots:
            continue
        actor = (ev.get("pubkey") or "").lower()
        if actor != roots[root_id]["pubkey"] and actor not in auth_maintainers:
            continue
        rank = (int(ev.get("created_at", 0)), eid)
        if rank > status_rank.get(root_id, (-1, "")):
            status_rank[root_id] = rank
            roots[root_id]["status"] = NIP34_KIND_TO_STATUS[kind]
            roots[root_id]["status_event_id"] = eid
            roots[root_id]["status_updated_at"] = int(ev.get("created_at", 0))

    return sorted(roots.values(), key=lambda r: (-r["created_at"], r["id"]))


def build_nip34_pr_event(
    repo_atag,
    subject,
    body,
    tip,
    clones=None,
    branch=None,
    merge_base=None,
    euc=None,
):
    owner_hex, _, canonical_atag = parse_repo_atag(repo_atag)
    subj = (subject or "").strip()
    if not subj:
        raise ValueError("--subject cannot be empty")
    tip_sha = (tip or "").strip().lower()
    if not _is_hex(tip_sha, 7, 64):
        raise ValueError(f"invalid tip commit SHA: {tip!r}")
    tags = [
        ["a", canonical_atag],
        ["p", owner_hex],
        ["subject", subj],
        ["c", tip_sha],
    ]
    clean_clones = [c.strip() for c in (clones or []) if c and c.strip()]
    if clean_clones:
        tags.append(["clone"] + clean_clones)
    if branch and branch.strip():
        tags.append(["branch-name", branch.strip()])
    if merge_base and merge_base.strip():
        mb = merge_base.strip().lower()
        if not _is_hex(mb, 7, 64):
            raise ValueError(f"invalid merge-base SHA: {merge_base!r}")
        tags.append(["merge-base", mb])
    if euc and euc.strip():
        tags.append(["r", euc.strip()])
    return 1618, tags, body or ""


def build_nip34_pr_update_event(
    root_pr_id,
    pr_author_hex,
    repo_atag,
    tip,
    clones=None,
    merge_base=None,
    euc=None,
):
    rid = (root_pr_id or "").strip().lower()
    if not _is_hex64(rid):
        raise ValueError("root PR event ID must be 64-char hex")
    author_hex = npub_to_hex(pr_author_hex)
    owner_hex, _, canonical_atag = parse_repo_atag(repo_atag)
    tip_sha = (tip or "").strip().lower()
    if not _is_hex(tip_sha, 7, 64):
        raise ValueError(f"invalid tip commit SHA: {tip!r}")
    tags = [["a", canonical_atag]]
    if euc and euc.strip():
        tags.append(["r", euc.strip()])
    tags.extend([
        ["E", rid],
        ["e", rid],
        ["P", author_hex],
        ["p", owner_hex],
    ])
    if author_hex != owner_hex:
        tags.append(["p", author_hex])
    tags.append(["c", tip_sha])
    clean_clones = [c.strip() for c in (clones or []) if c and c.strip()]
    if clean_clones:
        tags.append(["clone"] + clean_clones)
    if merge_base and merge_base.strip():
        mb = merge_base.strip().lower()
        if not _is_hex(mb, 7, 64):
            raise ValueError(f"invalid merge-base SHA: {merge_base!r}")
        tags.append(["merge-base", mb])
    return 1619, tags, ""


def build_nip34_issue_event(repo_atag, subject, body, labels=None):
    owner_hex, _, canonical_atag = parse_repo_atag(repo_atag)
    subj = (subject or "").strip()
    if not subj:
        raise ValueError("--subject cannot be empty")
    tags = [
        ["a", canonical_atag],
        ["p", owner_hex],
        ["subject", subj],
    ]
    seen_labels = set()
    for raw in labels or []:
        for part in str(raw).split(","):
            lbl = part.strip()
            if lbl and lbl not in seen_labels:
                seen_labels.add(lbl)
                tags.append(["t", lbl])
    return 1621, tags, body or ""


def resolve_nip34_prefix(id_or_prefix, events, kinds=(1617, 1618, 1621)):
    raw = (id_or_prefix or "").strip().lower()
    if not _is_hex(raw, 8, 64):
        raise ValueError("event ID or prefix must be 8 to 64 hex characters")
    by_id = {}
    for ev in events or []:
        if ev.get("kind") not in kinds:
            continue
        eid = (ev.get("id") or "").lower()
        if _is_hex64(eid) and eid.startswith(raw):
            by_id[eid] = ev
    if not by_id:
        raise ValueError(f"no matching NIP-34 event for {raw!r}")
    if len(by_id) > 1:
        sample = ", ".join(sorted(by_id)[:4])
        raise ValueError(f"ambiguous prefix {raw!r} matches {len(by_id)} events: {sample}")
    return next(iter(by_id.values()))


def _event_refs_root(tags, root_id):
    for t in tags or []:
        if isinstance(t, list) and len(t) >= 2 and t[0] in ("E", "e"):
            if (t[1] or "").lower() == root_id:
                return True
    return False


def summarize_nip34_item(root_event, related_events, owner_hex, maintainers=None):
    root_id = (root_event.get("id") or "").lower()
    auth_maintainers = {owner_hex.lower()}
    for m in maintainers or []:
        if _is_hex64(m):
            auth_maintainers.add(m.lower())

    combined = [root_event] + list(related_events or [])
    items = reconcile_nip34_items(combined, owner_hex, list(auth_maintainers))
    item = next((i for i in items if i["id"] == root_id), None)
    if not item:
        raise ValueError(f"root event {root_id!r} is not a supported NIP-34 item (1617/1618/1621)")

    seen = {}
    for ev in related_events or []:
        eid = (ev.get("id") or "").lower()
        if _is_hex64(eid) and eid != root_id:
            seen[eid] = ev

    timeline = []
    for eid, ev in seen.items():
        kind = ev.get("kind")
        tags = ev.get("tags", [])
        actor = (ev.get("pubkey") or "").lower()
        created_at = int(ev.get("created_at", 0))
        if kind == 1619 and _event_refs_root(tags, root_id):
            clones = []
            for t in tags:
                if isinstance(t, list) and len(t) >= 2 and t[0] == "clone":
                    clones.extend(c for c in t[1:] if isinstance(c, str) and c.strip())
            timeline.append({
                "id": eid,
                "kind": 1619,
                "type": "pr-update",
                "pubkey": actor,
                "authorized": actor == item["pubkey"] or actor in auth_maintainers,
                "created_at": created_at,
                "tip": _first_tag_val(tags, "c"),
                "merge_base": _first_tag_val(tags, "merge-base"),
                "clones": clones,
            })
        elif kind in NIP34_KIND_TO_STATUS and _status_target_root(tags) == root_id:
            timeline.append({
                "id": eid,
                "kind": kind,
                "type": "status",
                "status": NIP34_KIND_TO_STATUS[kind],
                "pubkey": actor,
                "authorized": actor == item["pubkey"] or actor in auth_maintainers,
                "created_at": created_at,
                "merge_commit": _first_tag_val(tags, "merge-commit"),
                "content": ev.get("content", ""),
            })
        elif kind == 1111 and _event_refs_root(tags, root_id):
            timeline.append({
                "id": eid,
                "kind": 1111,
                "type": "comment",
                "pubkey": actor,
                "created_at": created_at,
                "content": ev.get("content", ""),
            })

    timeline.sort(key=lambda e: (e["created_at"], e["id"]))
    root_tags = root_event.get("tags", [])
    root_clones = []
    for t in root_tags:
        if isinstance(t, list) and len(t) >= 2 and t[0] == "clone":
            root_clones.extend(c for c in t[1:] if isinstance(c, str) and c.strip())
    return {
        "item": item,
        "body": root_event.get("content", ""),
        "branch": _first_tag_val(root_tags, "branch-name") or None,
        "merge_base": _first_tag_val(root_tags, "merge-base") or None,
        "clones": root_clones,
        "timeline": timeline,
    }


def build_nip34_status_event(
    root_id,
    repo_atag,
    status_name,
    content="",
    merge_commit=None,
    applied_commits=None,
    quotes=None,
):
    rid = (root_id or "").strip().lower()
    if not _is_hex64(rid):
        raise ValueError("root event ID must be 64-char hex")
    if status_name not in NIP34_STATUS_KINDS:
        raise ValueError(f"status must be one of: {', '.join(sorted(NIP34_STATUS_KINDS))}")
    owner_hex, _, canonical_atag = parse_repo_atag(repo_atag)
    kind = NIP34_STATUS_KINDS[status_name]
    tags = [
        ["e", rid, "", "root"],
        ["p", owner_hex],
        ["a", canonical_atag],
    ]
    if merge_commit:
        tags.append(["merge-commit", merge_commit.strip()])
    commits = [c.strip() for c in (applied_commits or []) if c and c.strip()]
    if commits:
        tags.append(["applied-as-commits"] + commits)
    for q in quotes or []:
        qid = (q or "").strip().lower()
        if not _is_hex64(qid):
            raise ValueError(f"invalid -q event ID: {q!r}")
        tags.append(["q", qid])
    return kind, tags, content or ""


def parse_git_ls_remote(stdout):
    refs = {}
    for line in (stdout or "").splitlines():
        parts = line.strip().split("\t", 1)
        if len(parts) != 2:
            continue
        sha, ref = parts[0].strip(), parts[1].strip()
        if ref.endswith("^{}"):
            continue
        refs[ref] = sha
    return refs


def compare_repo_state(state_event, remote_refs):
    expected = {}
    for t in (state_event or {}).get("tags", []):
        if not isinstance(t, list) or len(t) < 2:
            continue
        ref, val = t[0], t[1]
        if ref.startswith("refs/") and not ref.endswith("^{}"):
            expected[ref] = val
    missing = []
    mismatched = []
    for ref, sha in sorted(expected.items()):
        actual = remote_refs.get(ref)
        if actual is None:
            missing.append({"ref": ref, "expected": sha})
        elif actual != sha:
            mismatched.append({"ref": ref, "expected": sha, "actual": actual})
    extra = sorted(r for r in remote_refs if r.startswith("refs/") and r not in expected)
    return {
        "in_sync": bool(expected) and not missing and not mismatched,
        "expected_count": len(expected),
        "missing": missing,
        "mismatched": mismatched,
        "extra": extra,
    }


def _fetch_latest_repo_event(kind, owner_hex, repo_id, relays, timeout=45):
    res = run_nak(
        ["req", "-k", str(kind), "-a", owner_hex, "-d", repo_id, "-l", "20"] + relays,
        timeout=timeout,
        exit_on_timeout=False,
    )
    events = [ev for ev in parse_jsonl_events(res.stdout) if ev.get("kind") == kind]
    if not events:
        return None
    events.sort(key=lambda e: (int(e.get("created_at", 0)), e.get("id", "")), reverse=True)
    return events[0]


def cmd_git_list(args):
    try:
        owner_hex, repo_id, canonical_atag = parse_repo_atag(args.repo)
    except ValueError as e:
        _err(str(e), code=2)

    relays = parse_relays(args.relay)
    seed_relays = relays or list(DEFAULT_GRASP_RELAYS)
    repo_ev = _fetch_latest_repo_event(30617, owner_hex, repo_id, seed_relays, timeout=args.timeout)
    meta = extract_repo_meta(repo_ev) if repo_ev else {"relays": [], "maintainers": [owner_hex]}
    if not relays:
        relays = meta["relays"] or list(DEFAULT_GRASP_RELAYS)

    res = run_nak(
        [
            "req",
            "-k", "1617",
            "-k", "1618",
            "-k", "1619",
            "-k", "1621",
            "-t", f"a={canonical_atag}",
            "-l", str(args.limit),
        ]
        + relays,
        timeout=args.timeout,
        exit_on_timeout=False,
    )
    all_events = parse_jsonl_events(res.stdout)
    root_ids = [
        ev["id"]
        for ev in all_events
        if ev.get("kind") in (1617, 1618, 1621) and _is_hex64(ev.get("id", ""))
    ]
    if root_ids:
        status_cmd = ["req", "-k", "1630", "-k", "1631", "-k", "1632", "-k", "1633"]
        for rid in sorted(set(root_ids)):
            status_cmd += ["-e", rid]
        status_cmd += ["-l", str(max(args.limit, len(root_ids) * 4))] + relays
        st_res = run_nak(status_cmd, timeout=args.timeout, exit_on_timeout=False)
        all_events.extend(parse_jsonl_events(st_res.stdout))
    items = reconcile_nip34_items(all_events, owner_hex, meta["maintainers"])
    if args.type == "proposals":
        items = [i for i in items if i["type"] in ("patch", "pr")]
    elif args.type == "issues":
        items = [i for i in items if i["type"] == "issue"]
    if args.state == "open":
        items = [i for i in items if i["status"] in ("open", "draft")]
    elif args.state == "closed":
        items = [i for i in items if i["status"] in ("applied", "closed")]

    payload = {
        "repo": canonical_atag,
        "relays": relays,
        "maintainers": meta["maintainers"],
        "count": len(items),
        "items": items,
    }
    if args.json:
        print(json.dumps(payload, indent=1))
    else:
        if not items:
            print(f"No matching NIP-34 items for {canonical_atag}")
            return
        for item in items:
            print(f"{item['status']:<8} {item['type']:<6} {item['id'][:12]}  {item['subject']}")


def cmd_git_status(args):
    try:
        kind, tags, content = build_nip34_status_event(
            args.root_id,
            args.repo,
            args.status,
            content=args.comment or "",
            merge_commit=args.merge_commit,
            applied_commits=args.applied_commit,
            quotes=args.quote,
        )
        owner_hex, repo_id, canonical_atag = parse_repo_atag(args.repo)
    except ValueError as e:
        _err(str(e), code=2)

    relays = parse_relays(args.relay)
    if not relays:
        if args.dry_run:
            relays = list(DEFAULT_GRASP_RELAYS)
        else:
            repo_ev = _fetch_latest_repo_event(30617, owner_hex, repo_id, DEFAULT_GRASP_RELAYS, timeout=args.timeout)
            relays = (extract_repo_meta(repo_ev)["relays"] if repo_ev else []) or list(DEFAULT_GRASP_RELAYS)

    if args.dry_run:
        plan = {
            "dry_run": True,
            "kind": kind,
            "status": args.status,
            "repo": canonical_atag,
            "tags": tags,
            "content": content,
            "relays": relays,
        }
        print(json.dumps(plan, indent=1) if args.json else f"[dry-run] would publish kind {kind} ({args.status}) for {args.root_id[:12]} to {', '.join(relays)}")
        return

    sign_env = load_signing_env(args.nsec_file)
    unsigned = {"kind": kind, "tags": tags, "content": content}
    published_ev, readback, missing_relays = _publish_and_readback(
        unsigned, relays, sign_env, expected_kind=kind, timeout=args.timeout, auth=True
    )
    ev_id = published_ev["id"]

    result = {
        "id": ev_id,
        "kind": kind,
        "status": args.status,
        "repo": canonical_atag,
        "readback": readback,
        "ok": not missing_relays,
    }
    if args.json:
        print(json.dumps(result, indent=1))
    else:
        print(f"published kind {kind} ({args.status}) id={ev_id} verified={len(relays) - len(missing_relays)}/{len(relays)} relays")
    if missing_relays:
        _err(f"readback failed on relays: {', '.join(missing_relays)}", code=1)


def cmd_git_pr(args):
    try:
        owner_hex, repo_id, canonical_atag = _resolve_repo_coord(args.repo, cwd=args.cwd)
    except ValueError as e:
        _err(str(e), code=2)

    body = _read_body_arg(args.body, args.body_file)
    relays = parse_relays(args.relay)
    clones = _parse_clones(args.clone)
    euc = ""
    if not args.dry_run:
        seed_relays = relays or list(DEFAULT_GRASP_RELAYS)
        repo_ev = _fetch_latest_repo_event(30617, owner_hex, repo_id, seed_relays, timeout=args.timeout)
        meta = extract_repo_meta(repo_ev) if repo_ev else {"relays": [], "clones": [], "euc": ""}
        if not relays:
            relays = meta["relays"] or list(DEFAULT_GRASP_RELAYS)
        if not clones:
            clones = [c for c in meta["clones"] if c.startswith(("https://", "http://"))]
        euc = meta.get("euc", "")
    elif not relays:
        relays = list(DEFAULT_GRASP_RELAYS)

    try:
        branch, tip, merge_base = _resolve_local_git_pr_refs(
            cwd=args.cwd, branch=args.branch, tip=args.tip, merge_base=args.merge_base
        )
        kind, tags, content = build_nip34_pr_event(
            canonical_atag,
            args.subject,
            body,
            tip,
            clones=clones,
            branch=branch,
            merge_base=merge_base,
            euc=euc or None,
        )
    except ValueError as e:
        _err(str(e), code=2)

    if not args.no_push and not clones and not args.dry_run:
        _err("no GRASP clone URLs found (pass --clone <url> or --no-push)", code=2)

    if args.dry_run:
        plan = {
            "dry_run": True,
            "kind": kind,
            "repo": canonical_atag,
            "tags": tags,
            "content": content,
            "relays": relays,
            "clones": [] if args.no_push else clones,
            "push_ref_template": "refs/nostr/<pr-event-id>",
        }
        print(
            json.dumps(plan, indent=1)
            if args.json
            else f"[dry-run] would publish kind 1618 PR ({args.subject}) tip={tip[:12]} to {', '.join(relays)}"
        )
        return

    sign_env = load_signing_env(args.nsec_file)
    unsigned = {"kind": kind, "tags": tags, "content": content}
    published_ev, readback, missing_relays = _publish_and_readback(
        unsigned, relays, sign_env, expected_kind=1618, timeout=args.timeout, auth=args.auth
    )
    pr_id = published_ev["id"]
    ref_name = f"refs/nostr/{pr_id}"

    push_results = []
    push_ok = True
    if not args.no_push:
        push_results, push_ok = _push_and_verify_grasp(
            tip, ref_name, clones, cwd=args.cwd, timeout=args.timeout
        )

    ok = (not missing_relays) and push_ok
    result = {
        "id": pr_id,
        "kind": 1618,
        "repo": canonical_atag,
        "tip": tip,
        "ref": ref_name,
        "readback": readback,
        "push": push_results,
        "ok": ok,
    }
    if args.json:
        print(json.dumps(result, indent=1))
    else:
        print(
            f"published kind 1618 PR id={pr_id} tip={tip[:12]} "
            f"relays={len(relays) - len(missing_relays)}/{len(relays)} "
            f"pushed={sum(1 for r in push_results if r['verified'])}/{len(push_results)}"
        )
    if not ok:
        problems = []
        if missing_relays:
            problems.append(f"readback failed on {', '.join(missing_relays)}")
        if not push_ok:
            failed_urls = [r["url"] for r in push_results if not r["verified"]]
            problems.append(f"push/ls-remote failed on {', '.join(failed_urls)}")
        _err("; ".join(problems), code=1)


def cmd_git_pr_update(args):
    try:
        owner_hex, repo_id, canonical_atag = _resolve_repo_coord(args.repo, cwd=args.cwd)
    except ValueError as e:
        _err(str(e), code=2)

    relays = parse_relays(args.relay)
    clones = _parse_clones(args.clone)
    euc = ""
    root_pr_id = args.pr_id.strip().lower()
    pr_author_hex = None

    if args.dry_run and _is_hex64(root_pr_id):
        if not relays:
            relays = list(DEFAULT_GRASP_RELAYS)
        if args.pr_author:
            pr_author_hex = _parse_pubkey_arg(args.pr_author, "--pr-author")
        else:
            pr_author_hex = owner_hex
    else:
        seed_relays = relays or list(DEFAULT_GRASP_RELAYS)
        repo_ev = _fetch_latest_repo_event(30617, owner_hex, repo_id, seed_relays, timeout=args.timeout)
        meta = extract_repo_meta(repo_ev) if repo_ev else {"relays": [], "clones": [], "euc": ""}
        if not relays:
            relays = meta["relays"] or list(DEFAULT_GRASP_RELAYS)
        if not clones:
            clones = [c for c in meta["clones"] if c.startswith(("https://", "http://"))]
        euc = meta.get("euc", "")

        root_ev = None
        if _is_hex64(root_pr_id):
            res = run_nak(["req", "-i", root_pr_id] + relays, timeout=args.timeout, exit_on_timeout=False)
            matches = [e for e in parse_jsonl_events(res.stdout) if e.get("kind") == 1618]
            if matches:
                root_ev = matches[0]
        if not root_ev:
            res = run_nak(
                ["req", "-k", "1618", "-t", f"a={canonical_atag}", "-l", "200"] + relays,
                timeout=args.timeout,
                exit_on_timeout=False,
            )
            try:
                root_ev = resolve_nip34_prefix(root_pr_id, parse_jsonl_events(res.stdout), kinds=(1618,))
            except ValueError as e:
                _err(str(e), code=2)
        root_pr_id = root_ev["id"].lower()
        pr_author_hex = (root_ev.get("pubkey") or "").lower()

    try:
        _, tip, merge_base = _resolve_local_git_pr_refs(
            cwd=args.cwd, branch=None, tip=args.tip, merge_base=args.merge_base
        )
        kind, tags, content = build_nip34_pr_update_event(
            root_pr_id,
            pr_author_hex,
            canonical_atag,
            tip,
            clones=clones,
            merge_base=merge_base,
            euc=euc or None,
        )
    except ValueError as e:
        _err(str(e), code=2)

    if not args.no_push and not clones and not args.dry_run:
        _err("no GRASP clone URLs found (pass --clone <url> or --no-push)", code=2)

    if args.dry_run:
        plan = {
            "dry_run": True,
            "kind": kind,
            "repo": canonical_atag,
            "root_pr_id": root_pr_id,
            "tags": tags,
            "content": content,
            "relays": relays,
            "clones": [] if args.no_push else clones,
            "push_ref_template": "refs/nostr/<update-event-id>",
        }
        print(
            json.dumps(plan, indent=1)
            if args.json
            else f"[dry-run] would publish kind 1619 update for PR {root_pr_id[:12]} tip={tip[:12]} to {', '.join(relays)}"
        )
        return

    sign_env = load_signing_env(args.nsec_file)
    unsigned = {"kind": kind, "tags": tags, "content": content}
    published_ev, readback, missing_relays = _publish_and_readback(
        unsigned, relays, sign_env, expected_kind=1619, timeout=args.timeout, auth=args.auth
    )
    update_id = published_ev["id"]
    ref_name = f"refs/nostr/{update_id}"

    push_results = []
    push_ok = True
    if not args.no_push:
        push_results, push_ok = _push_and_verify_grasp(
            tip, ref_name, clones, cwd=args.cwd, timeout=args.timeout
        )

    ok = (not missing_relays) and push_ok
    result = {
        "id": update_id,
        "kind": 1619,
        "root_pr_id": root_pr_id,
        "repo": canonical_atag,
        "tip": tip,
        "ref": ref_name,
        "readback": readback,
        "push": push_results,
        "ok": ok,
    }
    if args.json:
        print(json.dumps(result, indent=1))
    else:
        print(
            f"published kind 1619 update id={update_id} for PR {root_pr_id[:12]} tip={tip[:12]} "
            f"relays={len(relays) - len(missing_relays)}/{len(relays)} "
            f"pushed={sum(1 for r in push_results if r['verified'])}/{len(push_results)}"
        )
    if not ok:
        problems = []
        if missing_relays:
            problems.append(f"readback failed on {', '.join(missing_relays)}")
        if not push_ok:
            failed_urls = [r["url"] for r in push_results if not r["verified"]]
            problems.append(f"push/ls-remote failed on {', '.join(failed_urls)}")
        _err("; ".join(problems), code=1)


def cmd_git_issue(args):
    try:
        owner_hex, repo_id, canonical_atag = _resolve_repo_coord(args.repo, cwd=args.cwd)
    except ValueError as e:
        _err(str(e), code=2)

    body = _read_body_arg(args.body, args.body_file)
    try:
        kind, tags, content = build_nip34_issue_event(
            canonical_atag, args.subject, body, labels=args.label
        )
    except ValueError as e:
        _err(str(e), code=2)

    relays = parse_relays(args.relay)
    if not relays:
        if args.dry_run:
            relays = list(DEFAULT_GRASP_RELAYS)
        else:
            repo_ev = _fetch_latest_repo_event(30617, owner_hex, repo_id, DEFAULT_GRASP_RELAYS, timeout=args.timeout)
            relays = (extract_repo_meta(repo_ev)["relays"] if repo_ev else []) or list(DEFAULT_GRASP_RELAYS)

    if args.dry_run:
        plan = {
            "dry_run": True,
            "kind": kind,
            "repo": canonical_atag,
            "tags": tags,
            "content": content,
            "relays": relays,
        }
        print(
            json.dumps(plan, indent=1)
            if args.json
            else f"[dry-run] would publish kind 1621 issue ({args.subject}) to {', '.join(relays)}"
        )
        return

    sign_env = load_signing_env(args.nsec_file)
    unsigned = {"kind": kind, "tags": tags, "content": content}
    published_ev, readback, missing_relays = _publish_and_readback(
        unsigned, relays, sign_env, expected_kind=1621, timeout=args.timeout, auth=args.auth
    )
    ev_id = published_ev["id"]
    result = {
        "id": ev_id,
        "kind": 1621,
        "repo": canonical_atag,
        "subject": args.subject.strip(),
        "readback": readback,
        "ok": not missing_relays,
    }
    if args.json:
        print(json.dumps(result, indent=1))
    else:
        print(f"published kind 1621 issue id={ev_id} verified={len(relays) - len(missing_relays)}/{len(relays)} relays")
    if missing_relays:
        _err(f"readback failed on relays: {', '.join(missing_relays)}", code=1)


def cmd_git_show(args):
    try:
        owner_hex, repo_id, canonical_atag = _resolve_repo_coord(args.repo, cwd=args.cwd)
    except ValueError as e:
        _err(str(e), code=2)

    relays = parse_relays(args.relay)
    seed_relays = relays or list(DEFAULT_GRASP_RELAYS)
    repo_ev = _fetch_latest_repo_event(30617, owner_hex, repo_id, seed_relays, timeout=args.timeout)
    meta = extract_repo_meta(repo_ev) if repo_ev else {"relays": [], "maintainers": [owner_hex]}
    if not relays:
        relays = meta["relays"] or list(DEFAULT_GRASP_RELAYS)

    query_id = args.id.strip().lower()
    root_ev = None
    if _is_hex64(query_id):
        res = run_nak(["req", "-i", query_id] + relays, timeout=args.timeout, exit_on_timeout=False)
        matches = [e for e in parse_jsonl_events(res.stdout) if e.get("kind") in (1617, 1618, 1621)]
        if matches:
            root_ev = matches[0]
    if not root_ev:
        res = run_nak(
            ["req", "-k", "1617", "-k", "1618", "-k", "1621", "-t", f"a={canonical_atag}", "-l", "500"]
            + relays,
            timeout=args.timeout,
            exit_on_timeout=False,
        )
        try:
            root_ev = resolve_nip34_prefix(query_id, parse_jsonl_events(res.stdout))
        except ValueError as e:
            _err(str(e), code=2)

    root_id = root_ev["id"].lower()
    related = []
    for req_args in (
        ["req", "-k", "1619", "-k", "1630", "-k", "1631", "-k", "1632", "-k", "1633", "-k", "1111", "-e", root_id, "-l", "200"] + relays,
        ["req", "-k", "1619", "-k", "1111", "-t", f"E={root_id}", "-l", "200"] + relays,
    ):
        r = run_nak(req_args, timeout=args.timeout, exit_on_timeout=False)
        related.extend(parse_jsonl_events(r.stdout))

    summary = summarize_nip34_item(root_ev, related, owner_hex, meta["maintainers"])
    summary["repo"] = canonical_atag
    summary["relays"] = relays

    if args.json:
        print(json.dumps(summary, indent=1))
        return

    item = summary["item"]
    author_npub = hex_to_npub(item["pubkey"]) if _is_hex64(item["pubkey"]) else item["pubkey"]
    print(f"[{item['status']}] {item['type']} {item['id']}")
    print(f"Subject: {item['subject']}")
    print(f"Author:  {author_npub}")
    if item.get("labels"):
        print(f"Labels:  {', '.join(item['labels'])}")
    if summary.get("branch"):
        print(f"Branch:  {summary['branch']}")
    if item.get("latest_tip"):
        print(f"Tip:     {item['latest_tip']}")
    if summary.get("merge_base"):
        print(f"Base:    {summary['merge_base']}")
    if summary.get("body"):
        print("")
        print(summary["body"].rstrip())
    if summary["timeline"]:
        print("")
        print(f"Timeline ({len(summary['timeline'])}):")
        for entry in summary["timeline"]:
            who = entry["pubkey"][:12]
            if entry["type"] == "status":
                auth_tag = "" if entry["authorized"] else " [unauth]"
                detail = f" ({entry['merge_commit'][:12]})" if entry.get("merge_commit") else ""
                note = f" — {entry['content'].splitlines()[0][:80]}" if entry.get("content") else ""
                print(f"  status:{entry['status']}{auth_tag}{detail} by {who} at {entry['created_at']}{note}")
            elif entry["type"] == "pr-update":
                print(f"  pr-update tip={entry['tip'][:12]} by {who} at {entry['created_at']}")
            else:
                snippet = (entry.get("content") or "").strip().splitlines()
                first = snippet[0][:80] if snippet else ""
                print(f"  comment by {who} at {entry['created_at']}: {first}")


def cmd_git_verify(args):
    try:
        owner_hex, repo_id, canonical_atag = parse_repo_atag(args.repo)
    except ValueError as e:
        _err(str(e), code=2)

    relays = parse_relays(args.relay)
    seed_relays = relays or list(DEFAULT_GRASP_RELAYS)
    repo_ev = _fetch_latest_repo_event(30617, owner_hex, repo_id, seed_relays, timeout=args.timeout)
    if not repo_ev:
        _err(f"kind-30617 announcement not found for {canonical_atag}", code=1)
    meta = extract_repo_meta(repo_ev)
    state_relays = relays or meta["relays"] or seed_relays
    state_ev = _fetch_latest_repo_event(30618, owner_hex, repo_id, state_relays, timeout=args.timeout)
    if not state_ev:
        _err(f"kind-30618 state event not found for {canonical_atag}", code=1)

    http_clones = [c for c in meta["clones"] if c.startswith(("https://", "http://"))]
    git_bin = shutil.which("git")
    if not git_bin:
        _err("git not found on PATH", code=2)

    servers = []
    all_ok = bool(http_clones)
    for url in http_clones:
        try:
            proc = subprocess.run(
                [git_bin, "ls-remote", url],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=args.timeout,
            )
            if proc.returncode != 0:
                servers.append({"url": url, "in_sync": False, "error": proc.stderr.strip() or f"exit {proc.returncode}"})
                all_ok = False
                continue
            diff = compare_repo_state(state_ev, parse_git_ls_remote(proc.stdout))
            servers.append({"url": url, **diff})
            if not diff["in_sync"]:
                all_ok = False
        except subprocess.TimeoutExpired:
            servers.append({"url": url, "in_sync": False, "error": f"timed out after {args.timeout}s"})
            all_ok = False

    viewers = repo_viewer_urls(owner_hex, repo_id)
    result = {
        "repo": canonical_atag,
        "euc": meta["euc"],
        "relays": state_relays,
        "state_event_id": state_ev.get("id"),
        "ok": all_ok,
        "servers": servers,
        "viewers": viewers,
    }
    if args.json:
        print(json.dumps(result, indent=1))
    else:
        for srv in servers:
            tag = "OK" if srv.get("in_sync") else "DRIFT"
            detail = srv.get("error") or f"refs={srv.get('expected_count', 0)} missing={len(srv.get('missing', []))} mismatched={len(srv.get('mismatched', []))}"
            print(f"{tag:<6} {srv['url']}  ({detail})")
        if not http_clones:
            print("WARN   no HTTP/GRASP clone URLs announced in kind-30617")
        print("Viewers:")
        for name, vurl in viewers.items():
            print(f"  {name:<12} {vurl}")
    if not all_ok:
        sys.exit(1)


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
  nostrctl identity init --generate --operator npub1... --dry-run
  nostrctl identity set-operator npub1...
  nostrctl identity allow add npub1...
"""

IDENTITY_SHOW_EXAMPLES = """Examples:
  nostrctl identity show
  nostrctl identity show --json
"""

IDENTITY_INIT_EXAMPLES = """Examples:
  nostrctl identity init --generate --operator npub1... --dry-run
  nostrctl identity init --generate --operator npub1... --allow npub1...
  nostrctl identity init --nsec-file /path/to/0600.nsec
  nostrctl identity init --bunker-file /path/to/0600.bunker --npub npub1...
"""

WATCH_EXAMPLES = """Examples:
  nostrctl watch --dry-run
  nostrctl watch --once --backfill
  nostrctl watch --on-event 'python3 skills/nostr/scripts/on_event_conversation.py'
  nostrctl watch --all-notes --kinds notes,dms --relay wss://relay.primal.net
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

GIT_EXAMPLES = """Examples:
  nostrctl git list 30617:<owner-hex>:<repo> --state open
  nostrctl git show 6bef1ad7 --repo 30617:<owner-hex>:<repo>
  nostrctl git pr --repo 30617:<owner-hex>:<repo> --subject "fix: parser" --dry-run --json
  nostrctl git pr-update 6bef1ad7 --repo 30617:<owner-hex>:<repo> --dry-run --json
  nostrctl git issue --repo 30617:<owner-hex>:<repo> --subject "Bug" -t bug --dry-run --json
  nostrctl git status <root-id> --repo 30617:<owner-hex>:<repo> --status applied --merge-commit <sha> --dry-run
  nostrctl git verify 30617:<owner-hex>:<repo> --json
"""

GIT_LIST_EXAMPLES = """Examples:
  nostrctl git list 30617:<owner-hex>:<repo> --state open
  nostrctl git list 30617:<owner-npub>:<repo> --type proposals --json
"""

GIT_SHOW_EXAMPLES = """Examples:
  nostrctl git show 6bef1ad7 --repo 30617:<owner-hex>:<repo>
  nostrctl git show <64-char-event-id> --repo 30617:<owner-hex>:<repo> --json
"""

GIT_PR_EXAMPLES = """Examples:
  nostrctl git pr --repo 30617:<owner-hex>:<repo> --subject "feat: add parser" --body-file pr.md --dry-run --json
  nostrctl git pr --subject "fix: edge case" --clone https://relay.ngit.dev/<npub>/<repo>.git
"""

GIT_PR_UPDATE_EXAMPLES = """Examples:
  nostrctl git pr-update 6bef1ad7 --repo 30617:<owner-hex>:<repo> --dry-run --json
  nostrctl git pr-update <pr-event-id> --clone https://relay.ngit.dev/<npub>/<repo>.git
"""

GIT_ISSUE_EXAMPLES = """Examples:
  nostrctl git issue --repo 30617:<owner-hex>:<repo> --subject "Crash on empty input" -t bug --dry-run --json
  nostrctl git issue --subject "Docs update" --body-file issue.md -t docs
"""

GIT_STATUS_EXAMPLES = """Examples:
  nostrctl git status <root-id> --repo 30617:<owner-hex>:<repo> --status applied --merge-commit <sha> --dry-run
  nostrctl git status <root-id> --repo 30617:<owner-hex>:<repo> --status closed -c "Superseded."
"""

GIT_VERIFY_EXAMPLES = """Examples:
  nostrctl git verify 30617:<owner-hex>:<repo>
  nostrctl git verify 30617:<owner-npub>:<repo> --json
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
    p.add_argument("--operator", help="operator npub or hex pubkey allowed to trigger the agent")
    p.add_argument(
        "--allow",
        action="append",
        help=f"additional allowed npub or hex pubkey (repeatable, max {MAX_ALLOWLIST})",
    )
    p.add_argument("--force", action="store_true", help="overwrite an existing saved identity")
    p.add_argument("--dry-run", action="store_true", help="preview identity setup without writing files")
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_identity_init)

    p = id_sub.add_parser(
        "set-operator",
        help="set or update the primary operator npub/hex in identity.json",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("pubkey", help="operator npub or 64-char hex pubkey")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_identity_set_operator)

    allow_p = id_sub.add_parser(
        "allow",
        help=f"manage limited allowlist of additional pubkeys (max {MAX_ALLOWLIST})",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_debug_flag(allow_p)
    allow_sub = allow_p.add_subparsers(dest="allow_cmd", required=True)

    p = allow_sub.add_parser("list", help="list allowlisted pubkeys")
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_identity_allow)

    p = allow_sub.add_parser("add", help="add a pubkey to the allowlist")
    p.add_argument("pubkey", help="npub or 64-char hex pubkey")
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_identity_allow)

    p = allow_sub.add_parser("remove", help="remove a pubkey from the allowlist")
    p.add_argument("pubkey", help="npub or 64-char hex pubkey")
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_identity_allow)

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
    p.add_argument(
        "--relays",
        nargs="+",
        action="extend",
        required=True,
        help="relay URL(s) (space-, comma-separated, or repeatable)",
    )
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

    p = sub.add_parser(
        "watch",
        help="stream (or --once poll) operator/allowlist kind-1 mentions and NIP-17 DMs",
        epilog=WATCH_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--operator", help="override operator npub or hex pubkey")
    p.add_argument("--allow", action="append", help=f"extra allowed npub/hex (max {MAX_ALLOWLIST})")
    p.add_argument("--kinds", default="notes,dms", help="comma-separated subset of notes,dms (default: notes,dms)")
    p.add_argument(
        "--all-notes",
        action="store_true",
        help="watch all kind-1 notes from operator/allowlist (default: mentions/replies tagging the agent)",
    )
    p.add_argument("--relay", action="append", help="relay URL(s) for notes (and DM fallback)")
    p.add_argument("--dm-relay", action="append", help="override kind-10050 DM inbox relay URL(s)")
    p.add_argument("--once", action="store_true", help="one-shot poll until EOSE instead of streaming")
    p.add_argument("--backfill", action="store_true", help="process unseen events from the lookback window on first run")
    p.add_argument("--on-event", help="command to run per event (receives normalized JSON on stdin)")
    p.add_argument("--ack-on-success", action="store_true", help="mark event seen only after --on-event exits 0")
    p.add_argument("--state-file", help="override watch-seen.json path")
    p.add_argument("--nsec-file", help="path to 0600 key file for DM unwrapping")
    p.add_argument("--rate-limit", type=int, default=10, help="max callbacks per sender per minute; 0 disables (default 10)")
    p.add_argument("--timeout", type=int, default=120, help="per-callback timeout in seconds (default 120)")
    p.add_argument("--dry-run", action="store_true", help="print resolved watch plan as JSON and exit")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_watch)

    p = sub.add_parser(
        "reply",
        help="send a NIP-17 DM or kind-1 note reply using the saved agent identity",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--mode", choices=["nip17", "note"], required=True, help="reply transport mode")
    p.add_argument("--to", required=True, help="recipient npub or 64-char hex pubkey")
    p.add_argument("--reply-to", help="event ID being replied to (required for --mode note)")
    p.add_argument("--root", help="optional NIP-10 root event ID for threaded kind-1 replies")
    p.add_argument("--relay", action="append", help="target relay URL(s) (repeatable or comma-separated)")
    p.add_argument("--message", "-m", required=True, help="reply text (or '-' to read from stdin)")
    p.add_argument("--nsec-file", help="path to 0600 key file for signing")
    p.add_argument("--timeout", type=int, default=45)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_reply)

    git_p = sub.add_parser(
        "git",
        help="NIP-34 repository triage, status publishing, and multi-GRASP verification",
        epilog=GIT_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_debug_flag(git_p)
    git_sub = git_p.add_subparsers(dest="git_cmd", required=True)

    p = git_sub.add_parser(
        "list",
        help="list and reconcile NIP-34 patches, PRs, and issues",
        epilog=GIT_LIST_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("repo", help="repo coordinate 30617:<owner-hex-or-npub>:<repo>")
    p.add_argument("--relay", action="append", help="relay URL(s) (defaults to repo kind-30617 relays)")
    p.add_argument("--type", choices=["all", "proposals", "issues"], default="all")
    p.add_argument("--state", choices=["open", "closed", "all"], default="open")
    p.add_argument("-n", "--limit", type=int, default=200)
    p.add_argument("--timeout", type=int, default=45)
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_git_list)

    p = git_sub.add_parser(
        "show",
        help="inspect a single NIP-34 issue, patch, or PR by full ID or 8+ char prefix",
        epilog=GIT_SHOW_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("id", help="64-char hex event ID or 8+ char hex prefix")
    p.add_argument("--repo", help="repo coordinate 30617:<owner-hex-or-npub>:<repo> (default: detect from origin)")
    p.add_argument("--cwd", help="local git working directory for origin auto-detection")
    p.add_argument("--relay", action="append", help="relay URL(s) (defaults to repo kind-30617 relays)")
    p.add_argument("--timeout", type=int, default=45)
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_git_show)

    p = git_sub.add_parser(
        "pr",
        help="publish a NIP-34 branch PR (kind 1618), push refs/nostr/<id>, and verify",
        epilog=GIT_PR_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--repo", help="repo coordinate 30617:<owner-hex-or-npub>:<repo> (default: detect from origin)")
    p.add_argument("--cwd", help="local git working directory (default: current directory)")
    p.add_argument("--subject", required=True, help="PR title/subject")
    p.add_argument("--body", help="PR description text")
    p.add_argument("--body-file", help="read PR description from file")
    p.add_argument("--branch", help="branch name (default: current git branch)")
    p.add_argument("--tip", help="tip commit SHA (default: HEAD)")
    p.add_argument("--merge-base", help="merge-base commit SHA (default: auto-detect against origin)")
    p.add_argument("--clone", action="append", help="GRASP clone URL(s) to target (default: repo kind-30617 clones)")
    p.add_argument("--relay", action="append", help="target relay URL(s) (default: repo kind-30617 relays)")
    p.add_argument("--auth", action=argparse.BooleanOptionalAction, default=True, help="enable/disable NIP-42 AUTH on publish (default: enabled)")
    p.add_argument("--no-push", action="store_true", help="publish kind 1618 without pushing refs/nostr/<id>")
    p.add_argument("--nsec-file", help="path to 0600 key file for signing")
    p.add_argument("--timeout", type=int, default=60)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_git_pr)

    p = git_sub.add_parser(
        "pr-update",
        help="publish a NIP-34 PR update (kind 1619), push refs/nostr/<id>, and verify",
        epilog=GIT_PR_UPDATE_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("pr_id", help="root kind-1618 PR event ID or 8+ char hex prefix")
    p.add_argument("--repo", help="repo coordinate 30617:<owner-hex-or-npub>:<repo> (default: detect from origin)")
    p.add_argument("--cwd", help="local git working directory (default: current directory)")
    p.add_argument("--tip", help="updated tip commit SHA (default: HEAD)")
    p.add_argument("--merge-base", help="merge-base commit SHA (default: auto-detect against origin)")
    p.add_argument("--pr-author", help="PR author npub/hex (optional; used for offline --dry-run)")
    p.add_argument("--clone", action="append", help="GRASP clone URL(s) to target (default: repo kind-30617 clones)")
    p.add_argument("--relay", action="append", help="target relay URL(s) (default: repo kind-30617 relays)")
    p.add_argument("--auth", action=argparse.BooleanOptionalAction, default=True, help="enable/disable NIP-42 AUTH on publish (default: enabled)")
    p.add_argument("--no-push", action="store_true", help="publish kind 1619 without pushing refs/nostr/<id>")
    p.add_argument("--nsec-file", help="path to 0600 key file for signing")
    p.add_argument("--timeout", type=int, default=60)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_git_pr_update)

    p = git_sub.add_parser(
        "issue",
        help="publish a NIP-34 issue (kind 1621) with multi-relay readback",
        epilog=GIT_ISSUE_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--repo", help="repo coordinate 30617:<owner-hex-or-npub>:<repo> (default: detect from origin)")
    p.add_argument("--cwd", help="local git working directory for origin auto-detection")
    p.add_argument("--subject", required=True, help="issue title/subject")
    p.add_argument("--body", help="issue markdown body")
    p.add_argument("--body-file", help="read issue body from file")
    p.add_argument("-t", "--label", action="append", help="label tag (repeatable or comma-separated)")
    p.add_argument("--relay", action="append", help="target relay URL(s) (default: repo kind-30617 relays)")
    p.add_argument("--auth", action=argparse.BooleanOptionalAction, default=True, help="enable/disable NIP-42 AUTH on publish (default: enabled)")
    p.add_argument("--nsec-file", help="path to 0600 key file for signing")
    p.add_argument("--timeout", type=int, default=45)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_git_issue)

    p = git_sub.add_parser(
        "status",
        help="publish NIP-34 status event (1630-1633) with multi-relay readback",
        epilog=GIT_STATUS_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("root_id", help="64-char hex root event ID of the patch, PR, or issue")
    p.add_argument("--repo", required=True, help="repo coordinate 30617:<owner-hex-or-npub>:<repo>")
    p.add_argument("--status", choices=["open", "applied", "closed", "draft"], required=True)
    p.add_argument("--merge-commit", help="merge commit SHA (for --status applied)")
    p.add_argument("--applied-commit", action="append", help="applied commit SHA (repeatable)")
    p.add_argument("-q", "--quote", action="append", help="merged patch event ID to quote (repeatable)")
    p.add_argument("-c", "--comment", default="", help="optional resolution/status message")
    p.add_argument("--relay", action="append", help="target relay URL(s) (defaults to repo kind-30617 relays)")
    p.add_argument("--nsec-file", help="path to 0600 key file for signing")
    p.add_argument("--timeout", type=int, default=45)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_git_status)

    p = git_sub.add_parser(
        "verify",
        help="verify kind-30618 refs match git ls-remote across GRASP servers",
        epilog=GIT_VERIFY_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("repo", help="repo coordinate 30617:<owner-hex-or-npub>:<repo>")
    p.add_argument("--relay", action="append", help="relay URL(s) to query kind-30617/30618")
    p.add_argument("--timeout", type=int, default=45)
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_git_verify)

    args = ap.parse_args(argv)
    DEBUG = bool(getattr(args, "debug", False))
    args.func(args)


if __name__ == "__main__":
    main()
