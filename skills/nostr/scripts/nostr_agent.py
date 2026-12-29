#!/usr/bin/env python3
"""Checks the agent's Nostr inbox, prepares replies, and manages who may reach it.

Only the operator's and allowlisted senders' text is ever shown. `nak` does all key and relay work,
and nothing here publishes an event. See references/identity.md.
"""
import argparse
import collections
import hashlib
import http.client
import ipaddress
import json
import os
import pathlib
import re
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

import _aes_gcm

VERSION = "0.10.0"
DEFAULT_RELAYS = ["wss://relay.primal.net", "wss://relay.snort.social"]
DAY = 86400
NAK_PATIENCE = 7  # nak stops waiting for a relay after this many seconds, and still exits 0
MAX_PAGES = 25
CROWDED = 100
MAX_FILE = 25 * 1024 * 1024
MAX_REDIRECTS = 3
HEX_KEY = re.compile(r"[0-9a-f]{64}")
NAT64 = ipaddress.ip_network("64:ff9b::/96")
RELAY_URL = re.compile(r"wss?://\S+")
SERVED, NO_CHALLENGE, REFUSED = "served", "no challenge", "refused"

debugging = False


class SetupError(Exception):
    """Something the user has to fix: exit code 2."""


class DownloadError(Exception):
    """A file could not be fetched or decrypted: exit code 1."""


def note(text):
    print(f"[nostr_agent: {text}]", file=sys.stderr)


def redact(text):
    # nak puts the full bunker:// address, secret included, in its errors
    return re.sub(r"bunker://\S*", "bunker://<redacted>", text)


# ---- JSON ----

def _no_constant(name):
    raise ValueError(f"{name} is not JSON")


def parse(data):
    """The JSON value in data, or None. Fails on anything after the first value."""
    try:
        return json.loads(data.decode("utf-8", "replace"), parse_constant=_no_constant)
    except (ValueError, RecursionError):
        return None


def to_line(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def print_line(value):
    print(to_line(value))


def is_hex_key(value):
    return isinstance(value, str) and HEX_KEY.fullmatch(value) is not None


def is_int(value):
    return type(value) is int


def clean_tags(tags):
    if not isinstance(tags, list):
        return []
    return [tag for tag in tags if isinstance(tag, list) and tag and all(isinstance(item, str) for item in tag)]


def to_event(value):
    """The signed event in value with only its standard fields, or None. An extra field could hold anything."""
    if not isinstance(value, dict):
        return None
    tags = value.get("tags")
    valid = (
        is_hex_key(value.get("id"))
        and is_hex_key(value.get("pubkey"))
        and is_int(value.get("kind"))
        and is_int(value.get("created_at"))
        and isinstance(value.get("content"), str)
        and isinstance(value.get("sig"), str)
        and isinstance(tags, list)
        # An empty tag is odd, but nak signs and verifies it
        and len(clean_tags(tags)) == sum(tag != [] for tag in tags)
    )
    return {key: value[key] for key in ("id", "pubkey", "created_at", "kind", "tags", "content", "sig")} if valid else None


# ---- nak ----

NakResult = collections.namedtuple("NakResult", "status out err timed_out")
children = set()
children_lock = threading.RLock()  # a second signal can interrupt stop() itself


def run_nak(*args, secret="", stdin=None, timeout=None):
    """Runs nak, and kills it after timeout seconds, because it waits forever for a dead remote signer.

    An empty secret makes nak fail instead of signing with the machine's default key.
    """
    # nak does nothing when it is given an empty pipe, so without input it gets no pipe
    source = subprocess.DEVNULL if stdin is None else subprocess.PIPE
    start = time.monotonic()
    with children_lock:
        child = subprocess.Popen(
            ["nak", *args], stdin=source, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env={**os.environ, "NOSTR_SECRET_KEY": secret},
        )
        children.add(child)
    timed_out = False
    try:
        out, err = child.communicate(stdin, timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        child.kill()
        out, err = child.communicate()
    finally:
        with children_lock:
            children.discard(child)
    if debugging:
        note(redact(f"nak {' '.join(args)}: exit {child.returncode} after {time.monotonic() - start:.1f}s"))
    return NakResult(child.returncode, out, redact(err.decode("utf-8", "replace")), timed_out)


def stop(*_):
    # The lock is never released, so no thread can start another nak
    children_lock.acquire()
    for child in children:
        child.kill()
    os._exit(130)


def failure_reason(result, timeout):
    if result.timed_out:
        return f"no answer in {timeout} seconds"
    lines = [line for line in result.err.splitlines() if line.strip() and "failed to connect to any" not in line]
    return lines[-1] if lines else f"exit {result.status}"


def verified(events):
    """Is every ID and signature right? nak gets the events exactly as this script reads them."""
    return run_nak("verify", stdin="\n".join(json.dumps(event) for event in events).encode()).status == 0


def to_pubkey(text):
    pubkey = text.strip().lower()
    if pubkey.startswith("npub1"):
        pubkey = run_nak("decode", pubkey).out.decode("utf-8", "replace").strip()
    if not is_hex_key(pubkey):
        raise SetupError("not a pubkey; use an npub or 64 hex characters")
    return pubkey


# ---- identity ----

def config_file():
    base = os.environ.get("XDG_CONFIG_HOME") or pathlib.Path.home() / ".config"
    return pathlib.Path(base) / "nostr-agent" / "identity.json"


def history_file():
    base = os.environ.get("XDG_STATE_HOME") or pathlib.Path.home() / ".local" / "state"
    return pathlib.Path(base) / "nostr-agent" / "inbox-history.jsonl"


def read_identity():
    path = config_file()
    try:
        identity = parse(path.read_bytes())
    except OSError:
        raise SetupError(f"cannot read {path}; set up an identity first, or allow access to it if this is a sandbox")
    if not isinstance(identity, dict):
        raise SetupError(f"{path} is not valid JSON")
    return identity


def read_secret(path):
    try:
        with open(path, encoding="utf-8") as file:
            if os.fstat(file.fileno()).st_mode & 0o077:
                raise SetupError(f"other users can access {path}; run: chmod 600 on it")
            secret = file.readline().strip()
    except (OSError, ValueError):
        raise SetupError(f"cannot read the key file {path}")
    if not re.fullmatch(r"[!-~]+", secret):
        raise SetupError(f"the first line of {path} is empty or not a key")
    return secret


def own_pubkey(secret):
    return run_nak("key", "public", stdin=secret.encode()).out.decode("utf-8", "replace").strip()


def allowlist_of(identity):
    allowlist = identity.get("allowlist") or []
    if not isinstance(allowlist, list) or not all(isinstance(pubkey, str) for pubkey in allowlist):
        raise SetupError(f"{config_file()} has a broken allowlist")
    return [pubkey.lower() for pubkey in allowlist]


def trust_of(identity):
    """Maps each pubkey that may reach the agent to `operator` or `allowlist`."""
    trust = {pubkey: "allowlist" for pubkey in allowlist_of(identity)}
    operator = identity.get("operator")
    if operator is not None:
        trust[str(operator).lower()] = "operator"
    if not all(is_hex_key(pubkey) for pubkey in trust):
        raise SetupError("operator and allowlist must be 64-character hex pubkeys")
    return trust


class Agent:
    """The saved identity with its key loaded and checked."""

    def __init__(self, timeout):
        self.timeout = timeout
        identity = read_identity()
        secret_file = identity.get("secret_file") or identity.get("nsec_file")
        if not isinstance(secret_file, str):
            raise SetupError(f"{config_file()} names no secret_file")
        self.secret = read_secret(secret_file)
        self.bunker = self.secret.startswith("bunker://")
        saved = identity.get("pubkey") or identity.get("npub")
        if not isinstance(saved, str):
            raise SetupError(f"{config_file()} has no pubkey")
        try:
            self.pubkey = to_pubkey(saved)
        except SetupError:
            raise SetupError(f"{config_file()} has no valid pubkey")
        if not self.bunker and own_pubkey(self.secret) != self.pubkey:
            raise SetupError(f"the key in {secret_file} does not belong to the pubkey in {config_file()}")
        self.trust = trust_of(identity)
        self.trust.pop(self.pubkey, None)
        if not self.trust:
            raise SetupError(f"{config_file()} names no operator or allowlist, so nobody may reach the agent")

    def nak(self, *args, stdin=None, timeout=None):
        return run_nak(*args, secret=self.secret, stdin=stdin, timeout=timeout)

    def decrypt(self, peer, ciphertext):
        return self.nak("decrypt", "-p", peer, stdin=ciphertext.encode("utf-8", "replace"),
                        timeout=self.timeout if self.bunker else None)

    def tried(self, result):
        """Was there a real attempt to decrypt? If not, the message may be good, so it stays unseen.

        A signer that rejects the agent also gives a `response error:`, but as `failed to connect to bunker`.
        """
        if result.status == 0:
            return True
        return "failed to decrypt: response error:" in result.err if self.bunker else result.status > 0

    def signer_alive(self):
        """A live signer can stay silent on one message, for example when its answer is too large for the relay."""
        return self.tried(self.decrypt(self.pubkey, "junk"))


# ---- history ----

class History:
    def __init__(self, trust, dry_run=False):
        self.path = history_file()
        self.dry_run = dry_run
        self.seen = set()
        try:
            if not dry_run:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.touch()
            data = self.path.read_bytes() if self.path.exists() else b""
        except OSError:
            raise SetupError(f"cannot write {self.path}")
        for entry in map(parse, data.split(b"\n")):
            if not isinstance(entry, dict):
                continue
            # A sender who was ignored as a stranger and trusted later is shown after all
            if entry.get("status") == "ignored" and isinstance(entry.get("from"), str) and entry["from"] in trust:
                continue
            self.seen.update(entry[key] for key in ("id", "rumor_id") if isinstance(entry.get(key), str))

    def add(self, message, status, reply_id=None):
        """Records a message, never its text."""
        entry = {key: message.get(key) for key in ("id", "kind", "from", "sent")}
        entry.update(handled_at=int(time.time()), status=status, reply_id=reply_id)
        if message.get("rumor_id"):
            entry["rumor_id"] = message["rumor_id"]
        if not self.dry_run:
            with open(self.path, "a", encoding="utf-8") as file:
                file.write(to_line(entry) + "\n")
        return entry


# ---- inbox list ----

def rumor_id(rumor, sender):
    """The ID as in NIP-01, computed here because the sender could claim any."""
    fields = [0, sender, rumor["created_at"], rumor["kind"], rumor["tags"], rumor["content"]]
    return hashlib.sha256(to_line(fields).encode("utf-8", "replace")).hexdigest()


class Check:
    """One look at the relays. `messages` holds what to show, and `incomplete` says if something may be missing."""

    def __init__(self, agent, history, days):
        self.agent = agent
        self.history = history
        self.messages = {}
        self.incomplete = False
        now = int(time.time())
        self.since = now - days * DAY
        # Relays leave out events dated in the future unless asked, and senders' clocks can be fast
        self.until = now + 900

    def warn(self, text):
        note(text)
        self.incomplete = True

    def fetch(self, relay, *flags):
        """Returns how the login went and the events. Warns when the relay did not serve them all."""
        # shortcut: nak v0.23.0 hides a connection that drops halfway, so detect it here once nak reports it
        start = time.monotonic()
        result = self.agent.nak("req", "--auth", *flags, relay, timeout=self.agent.timeout)
        if "no challenge, can't AUTH" in result.err:
            return NO_CHALLENGE, []
        if result.status == 3 and "authenticating as" in result.err:
            self.warn(f"{relay} refused the login, so messages may be missing")
            return REFUSED, []
        if result.status != 0 or "CLOSED:" in result.err or "auth failed" in result.err:
            self.warn(f"{relay} failed: {failure_reason(result, self.agent.timeout)}")
        elif time.monotonic() - start >= NAK_PATIENCE:
            self.warn(f"{relay} was too slow, so messages may be missing")
        lines = [line for line in result.out.split(b"\n") if line.startswith(b"{")]
        events = [event for event in (to_event(parse(line)) for line in lines) if event]
        if len(events) < len(lines):
            self.warn(f"{relay} sent {len(lines) - len(events)} broken events, which were dropped")
        # nak req does not check the ID, so a relay could repeat a handled message under a new one
        if events and not verified(events):
            self.warn(f"{relay} sent invalid events, so all of its answer was dropped")
            events = []
        return SERVED, events

    def fetch_public(self, relay):
        """The agent's DM relay lists and the mentions of it."""
        _, lists = self.fetch(relay, "-k", "10050", "-a", self.agent.pubkey)
        authors = [flag for pubkey in self.agent.trust for flag in ("-a", pubkey)]
        _, notes = self.fetch(relay, "--paginate", "-k", "1", "-p", self.agent.pubkey, *authors,
                              "-s", str(self.since), "-u", str(self.until))
        return lists, notes

    def fetch_wraps(self, relay):
        """Some relays leave out DMs before a login instead of asking for one, so log in first."""
        # Senders may date a gift wrap up to two days back (NIP-59)
        since = self.since - 2 * DAY
        found, before, login = [], self.until, True
        pages = misses = 0
        crowded = False
        for _ in range(MAX_PAGES):
            outcome, page = self.fetch(
                relay, f"--force-pre-auth={'true' if login else 'false'}", "--paginate", "-k", "1059",
                "-p", self.agent.pubkey, "-s", str(since), "-u", str(before))
            if outcome != SERVED:
                if not login:
                    break
                # nak waits only a moment for the challenge, so a slow relay gets three tries
                misses += 1
                login = outcome == NO_CHALLENGE and misses < 3
                continue
            if not page:
                break
            found += page
            # A relay that has more events of one second than fit on a page hides the rest, and nak stops
            # paging there. Then this loop finds older events, or many share a date
            pages += 1
            dates = collections.Counter(event["created_at"] for event in page)
            crowded = crowded or pages > 1 or max(dates.values()) >= CROWDED
            if min(dates) - 1 >= before:
                break
            before = min(dates) - 1
        if crowded:
            self.warn(f"{relay} has many messages with the same date, which can hide others")
        return found

    def run(self, relays):
        lists, notes = [], []
        with ThreadPoolExecutor(max_workers=8) as pool:
            for some_lists, some_notes in pool.map(self.fetch_public, relays):
                lists += some_lists
                notes += some_notes
            for event in notes:
                self.open_mention(event)
            wraps = [wrap for found in pool.map(self.fetch_wraps, self.inbox_relays(lists) or relays) for wrap in found]
        self.open_wraps(wraps)
        return sorted(self.messages.values(), key=lambda message: (message["sent"], message["id"]))

    def inbox_relays(self, lists):
        own = [event for event in lists if event["kind"] == 10050 and event["pubkey"] == self.agent.pubkey]
        if not own:
            return []
        newest = max(own, key=lambda event: event["created_at"])
        return sorted({tag[1] for tag in newest["tags"]
                       if len(tag) > 1 and tag[0] == "relay" and RELAY_URL.fullmatch(tag[1])})

    def open_mention(self, event):
        trust = self.agent.trust.get(event["pubkey"])
        mentioned = any(tag[:2] == ["p", self.agent.pubkey] for tag in event["tags"])
        if event["kind"] == 1 and trust and mentioned and event["id"] not in self.history.seen:
            self.messages[event["id"]] = {
                "id": event["id"], "kind": 1, "from": event["pubkey"], "trust": trust,
                "sent": event["created_at"], "content": event["content"], "tags": event["tags"],
            }

    def open_wraps(self, wraps):
        unseen = {wrap["id"]: wrap for wrap in wraps if wrap["kind"] == 1059 and wrap["id"] not in self.history.seen}
        shown = set()
        for _, wrap in sorted(unseen.items()):
            if not self.open_wrap(wrap, shown):
                break

    def show(self, wrap, sender, trust, problem):
        """Shows a message without any text from its sender."""
        self.messages[wrap["id"]] = {
            "id": wrap["id"], "kind": 1059, "from": sender, "trust": trust,
            "sent": wrap["created_at"], "problem": problem,
        }

    def ignore(self, wrap, sender=None, status="ignored", rumor=None):
        """Saved at once, so that a check which is stopped early makes progress."""
        message = {"id": wrap["id"], "kind": 1059, "from": sender, "sent": wrap["created_at"], "rumor_id": rumor}
        try:
            self.history.add(message, status)
        except OSError:
            self.warn(f"cannot write {self.history.path}")

    def no_answer(self, result, wrap, sender, trust):
        """The message stays unseen. Returns whether the signer can still open others."""
        signer = "remote signer" if self.agent.bunker else "nak"
        self.warn(f"{signer} failed on {wrap['id']}: {failure_reason(result, self.agent.timeout)}")
        if not result.timed_out:
            return True
        if not self.agent.signer_alive():
            return False
        self.show(wrap, sender, trust, "the remote signer gave no answer")
        return True

    def open_wrap(self, wrap, shown):
        """Decrypts one gift wrap. Returns False when it is no use to go on with the others."""
        # `nak gift unwrap` would ask public relays about the agent and the sender
        result = self.agent.decrypt(wrap["pubkey"], wrap["content"])
        if not self.agent.tried(result):
            return self.no_answer(result, wrap, None, "unreadable")
        if result.status != 0:
            self.show(wrap, None, "unreadable", "cannot be decrypted")
            # A signer can also refuse a good wrap, so the agent decides about that one
            if not self.agent.bunker:
                self.ignore(wrap)
            return True

        # The seal's signature is the only proof of who sent the message
        seal = to_event(parse(result.out))
        if not seal or seal["kind"] != 13 or not verified([seal]):
            self.show(wrap, None, "unreadable", "has no valid seal")
            self.ignore(wrap)
            return True
        sender = seal["pubkey"]
        if sender == self.agent.pubkey:
            self.ignore(wrap, sender)
            return True
        trust = self.agent.trust.get(sender)
        if not trust:
            self.show(wrap, sender, "stranger", "not on the allowlist")
            self.ignore(wrap, sender)
            return True

        result = self.agent.decrypt(sender, seal["content"])
        if not self.agent.tried(result):
            return self.no_answer(result, wrap, sender, trust)
        rumor = parse(result.out) if result.status == 0 else None
        if not isinstance(rumor, dict) or not isinstance(rumor.get("content"), str):
            self.show(wrap, sender, trust,
                      "cannot be decrypted; the sender may use a separate encryption key (NIP-4E)")
            return True
        # NIP-17: otherwise a sender could pass a message off as someone else's
        if str(rumor.get("pubkey") or sender).lower() != sender:
            self.show(wrap, sender, trust, "names another sender than the one who signed it")
            return True
        rumor = {
            "created_at": rumor["created_at"] if is_int(rumor.get("created_at")) else wrap["created_at"],
            "kind": rumor["kind"] if is_int(rumor.get("kind")) else None,
            "tags": clean_tags(rumor.get("tags")), "content": rumor["content"],
        }
        message_id = rumor_id(rumor, sender)
        if message_id in self.history.seen:
            self.ignore(wrap, sender, "duplicate", message_id)
            return True
        if message_id in shown:
            return True
        shown.add(message_id)
        self.messages[wrap["id"]] = {
            "id": wrap["id"], "kind": 1059, "from": sender, "trust": trust,
            "sent": rumor["created_at"], "rumor_id": message_id, "rumor_kind": rumor["kind"],
            "content": rumor["content"], "tags": rumor["tags"],
        }
        return True


def inbox_list(args):
    agent = Agent(args.timeout)
    check = Check(agent, History(agent.trust, args.dry_run), args.days)
    for message in check.run(args.relay or DEFAULT_RELAYS):
        print_line(message)
    return 1 if check.incomplete else 0


# ---- inbox draft, mark, download ----

def find_message(args):
    try:
        data = pathlib.Path(args.inbox).read_bytes()
    except OSError:
        raise SetupError(f"cannot read {args.inbox}")
    for message in map(parse, data.split(b"\n")):
        if isinstance(message, dict) and message.get("id") == args.id:
            return message
    raise SetupError(f"{args.inbox} has no message {args.id}")


def thread_tags(message):
    # Older clients mark a note that is only quoted as `mention`
    parents = [tag for tag in clean_tags(message.get("tags"))
               if tag[0] == "e" and len(tag) > 1 and tag[3:4] != ["mention"]]
    roots = [tag for tag in parents if tag[3:4] == ["root"]]
    if not parents:
        return [["e", message["id"], "", "root"]]
    return [["e", (roots + parents)[0][1], "", "root"], ["e", message["id"], "", "reply"]]


def inbox_draft(args):
    message = find_message(args)
    if not is_hex_key(message.get("from")):
        raise SetupError("the sender of this message is unknown, so it cannot be answered")
    try:
        text = pathlib.Path(args.file).read_bytes().decode("utf-8")
    except (OSError, ValueError):
        raise SetupError(f"cannot read {args.file} as text")
    if not text.strip():
        raise SetupError(f"{args.file} is empty")
    recipient = ["p", message["from"]]
    if message.get("kind") == 1:
        kind, tags = 1, thread_tags(message) + [recipient]
    else:
        kind, tags = 14, [recipient]
    print_line({"kind": kind, "created_at": int(time.time()), "tags": tags, "content": text})
    return 0


def inbox_mark(args):
    message = find_message(args)
    history = History({}, args.dry_run)
    try:
        print_line(history.add(message, "replied" if args.reply else "read", args.reply))
    except OSError:
        raise SetupError(f"cannot write {history.path}")
    return 0


def public_addresses(host, port):
    """The addresses of host. Refuses local ones, or a sender could make the agent call a private service."""
    try:
        addresses = list(dict.fromkeys(info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)))
    except (OSError, UnicodeError):
        raise DownloadError(f"cannot find {host}")
    for address in addresses:
        ip = ipaddress.ip_address(address.split("%")[0])
        if ip in NAT64:
            ip = ipaddress.ip_address(int(ip) & 0xFFFFFFFF)  # the IPv4 address that this one leads to
        if not ip.is_global or ip.is_multicast:
            raise DownloadError(f"{host} is not a public address")
    return addresses


def time_left(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise DownloadError("the download took too long")
    return left


class PinnedConnection(http.client.HTTPSConnection):
    """Connects to the addresses that were checked, not to what a second DNS lookup says."""

    def __init__(self, host, port, addresses, deadline):
        self.tls = ssl.create_default_context()
        super().__init__(host, port, context=self.tls)
        self.addresses = addresses
        self.deadline = deadline
        self.stoppable = None

    def connect(self):
        for tried, address in enumerate(self.addresses):
            # A dead address, such as broken IPv6, must leave time for the others
            patience = min(10, time_left(self.deadline) / (len(self.addresses) - tried))
            try:
                plain = socket.create_connection((address, self.port), patience)
                break
            except OSError as error:
                failure = error
        else:
            raise failure
        plain.settimeout(time_left(self.deadline))
        # http.client forgets self.sock while it still reads the body, if the server closes the connection
        self.sock = self.stoppable = self.tls.wrap_socket(
            plain, server_hostname=self.host, do_handshake_on_connect=False)
        self.sock.do_handshake()

    def interrupt(self):
        """Ends a read in another thread, because a socket's own timeout starts again with every byte."""
        if self.stoppable:
            try:
                socket.socket.shutdown(self.stoppable, socket.SHUT_RDWR)
            except OSError:
                pass


def fetch_file(url, deadline):
    for _ in range(MAX_REDIRECTS + 1):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https" or not re.fullmatch(r"[\w.:-]+", parts.hostname or ""):
            raise DownloadError("only https links are downloaded")
        port = parts.port or 443
        addresses = public_addresses(parts.hostname, port)
        connection = PinnedConnection(parts.hostname, port, addresses, deadline)
        timer = threading.Timer(time_left(deadline), connection.interrupt)
        timer.daemon = True
        timer.start()
        try:
            connection.request("GET", urllib.parse.urlunsplit(("", "", parts.path or "/", parts.query, "")))
            response = connection.getresponse()
            if response.status in (301, 302, 303, 307, 308):
                url = urllib.parse.urljoin(url, response.getheader("Location") or "")
                continue
            if response.status != 200:
                raise DownloadError(f"{parts.hostname} answered with status {response.status}")
            return read_limited(response, deadline)
        except (OSError, http.client.HTTPException):
            time_left(deadline)  # says so if the time is up, whatever error that caused
            raise
        finally:
            timer.cancel()
            connection.close()
    raise DownloadError("too many redirects")


def read_limited(response, deadline):
    data = bytearray()
    while True:
        chunk = response.read1(65536)
        time_left(deadline)
        if not chunk:
            return bytes(data)
        data += chunk
        if len(data) > MAX_FILE:
            raise DownloadError(f"the file is larger than {MAX_FILE // 1024 ** 2} MB")


def decrypt_file(data, tags):
    if tags.get("encryption-algorithm", "").lower() != "aes-gcm":
        raise DownloadError("the file uses an unknown encryption")
    if "x" in tags and hashlib.sha256(data).hexdigest() != tags["x"].lower():
        raise DownloadError("the server sent another file than the sender named")
    try:
        key, nonce = (bytes.fromhex(tags[name]) for name in ("decryption-key", "decryption-nonce"))
        plain = _aes_gcm.decrypt(key, nonce, data)
    except KeyError:
        raise DownloadError("the message has no decryption key")
    except ValueError as error:
        raise DownloadError(f"cannot decrypt the file: {error}")
    if "ox" in tags and hashlib.sha256(plain).hexdigest() != tags["ox"].lower():
        raise DownloadError("the decrypted file is not the one that the sender named")
    return plain


def inbox_download(args):
    message = find_message(args)
    if message.get("from") not in trust_of(read_identity()):
        raise SetupError("only files from the operator and allowlisted senders are downloaded")
    if message.get("rumor_kind") != 15 or not isinstance(message.get("content"), str):
        raise SetupError("this message is not an encrypted file")
    output = pathlib.Path(args.output)
    if os.path.lexists(output):
        raise SetupError(f"{output} already exists")
    pairs = [tag for tag in clean_tags(message.get("tags")) if len(tag) > 1]
    tags = {tag[0]: tag[1] for tag in reversed(pairs)}
    urls = [message["content"].strip()] + [tag[1] for tag in pairs if tag[0] == "fallback"][:4]
    # The sender claims the type; nothing here checks it
    summary = {"path": str(output), "type": tags.get("file-type")}
    if args.dry_run:
        print_line({**summary, "urls": urls})
        return 0
    for url in urls:
        try:
            plain = decrypt_file(fetch_file(url, time.monotonic() + args.timeout), tags)
            break
        except (DownloadError, OSError, http.client.HTTPException, ValueError) as error:
            # Other errors can quote the server, and an agent reads this
            reason = error if isinstance(error, (DownloadError, OSError)) else type(error).__name__
            note(f"cannot download the file: {reason}")
    else:
        return 1
    try:
        with open(output, "xb") as file:
            file.write(plain)
    except OSError as error:
        raise SetupError(f"cannot write {output}: {error.strerror}")
    print_line({**summary, "size": len(plain)})
    return 0


# ---- identity create, allowlist ----

def bunker_pubkey(secret, timeout):
    """Learns the pubkey from an event that the signer signs and nobody publishes."""
    result = run_nak("event", "-k", "1", "-c", "check", secret=secret, timeout=timeout)
    event = to_event(parse(result.out))
    if not event:
        raise SetupError(f"the remote signer failed: {failure_reason(result, timeout)}")
    return event["pubkey"]


def identity_create(args):
    path = config_file()
    default_name = "bunker.uri" if args.mode == "bunker" else "agent.nsec"
    if args.mode == "operator-key" and not args.secret_file:
        raise SetupError("--mode operator-key needs --secret-file")
    if os.path.lexists(path):
        raise SetupError(f"{path} already exists; only the operator may have it replaced, so move it aside first")
    secret_file = os.path.abspath(args.secret_file or path.parent / default_name)
    secret = read_secret(secret_file)
    if secret.startswith("bunker://") != (args.mode == "bunker"):
        raise SetupError(f"the key in {secret_file} does not fit --mode {args.mode}")
    operator = to_pubkey(args.operator)
    pubkey = bunker_pubkey(secret, args.timeout) if args.mode == "bunker" else own_pubkey(secret)
    if not is_hex_key(pubkey):
        raise SetupError(f"{secret_file} holds no valid key")
    identity = {"mode": args.mode, "pubkey": pubkey, "secret_file": secret_file, "operator": operator, "allowlist": []}
    if not args.dry_run:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "x", encoding="utf-8") as file:
                file.write(json.dumps(identity, indent=2) + "\n")
        except OSError as error:
            raise SetupError(f"cannot write {path}: {error.strerror}")
    print_line(identity)
    return 0


def save_allowlist(identity, allowlist, dry_run):
    identity["allowlist"] = allowlist
    if not dry_run:
        path = config_file().resolve()
        draft = path.with_name(path.name + ".new")
        try:
            draft.write_text(json.dumps(identity, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            draft.replace(path)
        except OSError as error:
            raise SetupError(f"cannot write {path}: {error.strerror}")
    print_line({"operator": identity.get("operator"), "allowlist": allowlist})
    return 0


def allowlist_add(args):
    identity = read_identity()
    return save_allowlist(identity, sorted({*allowlist_of(identity), to_pubkey(args.pubkey)}), args.dry_run)


def allowlist_remove(args):
    identity = read_identity()
    allowlist, pubkey = allowlist_of(identity), to_pubkey(args.pubkey)
    is_operator = pubkey == str(identity.get("operator")).lower()
    if pubkey not in allowlist:
        raise SetupError(f"{pubkey} is " + ("the operator, who is " if is_operator else "") + "not on the allowlist")
    if is_operator:
        note(f"{pubkey} is also the operator, and can still reach the agent")
    return save_allowlist(identity, sorted(set(allowlist) - {pubkey}), args.dry_run)


# ---- command line ----

def matching(pattern, description):
    def check(text):
        if not re.fullmatch(pattern, text):
            raise argparse.ArgumentTypeError(f"needs {description}")
        return text
    return check


def number(pattern, description):
    check = matching(pattern, description)
    return lambda text: int(check(text))


EXAMPLES = """Examples:
  python3 scripts/nostr_agent.py inbox list > inbox.jsonl
  python3 scripts/nostr_agent.py inbox draft <id> --inbox inbox.jsonl --file reply.txt > draft.json
  python3 scripts/nostr_agent.py inbox mark <id> --inbox inbox.jsonl --reply <reply-id>
  python3 scripts/nostr_agent.py inbox download <id> --inbox inbox.jsonl --output picture.jpg
  python3 scripts/nostr_agent.py identity create --mode generated --operator <npub>
  python3 scripts/nostr_agent.py allowlist remove <npub>

Environment:
  XDG_CONFIG_HOME  holds nostr-agent/identity.json (default: .config in the home folder)
  XDG_STATE_HOME   holds nostr-agent/inbox-history.jsonl (default: .local/state in the home folder)

Exit codes: 0 done, 1 something failed so messages or a file may be missing, 2 usage or setup problem"""


def build_parser():
    root = argparse.ArgumentParser(
        prog="nostr_agent.py", description=__doc__, epilog=EXAMPLES, allow_abbrev=False,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    root.add_argument("-V", "--version", action="version", version=f"nostr_agent {VERSION}")
    nouns = root.add_subparsers(dest="noun", required=True, metavar="<command>")
    groups = {}

    def command(noun, verb, run, summary, example, writes=True):
        if noun not in groups:
            parser = nouns.add_parser(noun, help=f"{noun} commands", epilog=EXAMPLES, allow_abbrev=False,
                                      formatter_class=argparse.RawDescriptionHelpFormatter)
            groups[noun] = parser.add_subparsers(dest="verb", required=True, metavar="<command>")
        parser = groups[noun].add_parser(
            verb, help=summary, description=summary, allow_abbrev=False,
            epilog=f"Examples:\n  python3 scripts/nostr_agent.py {noun} {verb} {example}",
            formatter_class=argparse.RawDescriptionHelpFormatter)
        parser.set_defaults(run=run)
        parser.add_argument("--debug", action="store_true", help="show nak commands and tracebacks, without keys")
        if writes:
            parser.add_argument("--dry-run", action="store_true", help="show the result, but write no file")
        return parser

    def add_timeout(parser, what):
        parser.add_argument("--timeout", type=number(r"[1-9][0-9]{0,3}", "a number of seconds"), default=60,
                            metavar="N", help=f"seconds to wait for {what} (default: 60)")

    def add_message(parser):
        parser.add_argument("id", type=matching(r"[0-9a-f]{64}", "a message ID of 64 hex characters"))
        parser.add_argument("--inbox", required=True, metavar="FILE", help="saved output of `inbox list`")

    parser = command("inbox", "list", inbox_list,
                     "Print unhandled mentions and DMs as JSON lines, oldest first.",
                     "--days 30 > inbox.jsonl")
    parser.add_argument("--days", type=number(r"[0-9]{1,4}", "a number of days"), default=14, metavar="N",
                        help="how far back to look (default: 14)")
    parser.add_argument("--relay", action="append", type=matching(r"wss?://\S+", "a ws:// or wss:// URL"), metavar="URL",
                        help="relay for mentions and for the kind-10050 inbox lookup (repeatable)")
    add_timeout(parser, "one relay or remote signer request")

    parser = command("inbox", "draft", inbox_draft,
                     "Print an unsigned reply to a message, for `nak gift wrap` (DM) or `nak event` (mention).",
                     "<id> --inbox inbox.jsonl --file reply.txt > draft.json", writes=False)
    add_message(parser)
    parser.add_argument("--file", required=True, metavar="FILE", help="text file with the reply")

    parser = command("inbox", "mark", inbox_mark, "Record a message as handled, so that it is not listed again.",
                     "<id> --inbox inbox.jsonl --reply <reply-id>")
    add_message(parser)
    parser.add_argument("--reply", type=matching(r"[0-9a-f]{64}", "an event ID of 64 hex characters"), metavar="ID",
                        help="ID of the reply that was sent; leave it out if there is none")

    parser = command("inbox", "download", inbox_download,
                     "Fetch and decrypt a picture or other file that a trusted sender sent.",
                     "<id> --inbox inbox.jsonl --output picture.jpg")
    add_message(parser)
    parser.add_argument("--output", required=True, metavar="FILE", help="new file to write")
    add_timeout(parser, "each link to the file")

    parser = command("identity", "create", identity_create, "Save which key the agent uses and who its operator is.",
                     "--mode generated --operator <npub>")
    parser.add_argument("--mode", required=True, choices=["generated", "operator-key", "bunker"])
    parser.add_argument("--operator", required=True, metavar="PUBKEY", help="the operator's npub or hex pubkey")
    parser.add_argument("--secret-file", metavar="FILE",
                        help="0600 key file (default: agent.nsec or bunker.uri next to identity.json)")
    add_timeout(parser, "the remote signer")

    for verb, run, summary in (
        ("add", allowlist_add, "Let a sender reach the agent."),
        ("remove", allowlist_remove, "Stop a sender from reaching the agent."),
    ):
        parser = command("allowlist", verb, run, summary, "<npub>")
        parser.add_argument("pubkey", help="npub or hex pubkey")
    return root


def main():
    global debugging
    args = build_parser().parse_args()
    debugging = args.debug
    os.umask(0o077)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(errors="replace")
    for name in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        if signal.getsignal(name) != signal.SIG_IGN:  # nohup ignores SIGHUP on purpose
            signal.signal(name, stop)
    try:
        if not shutil.which("nak"):
            raise SetupError("missing tool: nak")
        # In a thread, so that a signal never interrupts code that holds children_lock
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(args.run, args).result()
    except Exception as error:
        if debugging:
            traceback.print_exc()
        if isinstance(error, SetupError):
            note(str(error))
            return 2
        note(f"unexpected {type(error).__name__}; run again with --debug")
        return 1


if __name__ == "__main__":
    sys.exit(main())
