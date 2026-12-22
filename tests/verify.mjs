import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const rootDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

const manifests = [
  "plugin.json",
  ".antigravity-plugin/plugin.json",
  ".claude-plugin/plugin.json",
  ".claude-plugin/marketplace.json",
  ".codex-plugin/plugin.json",
  ".agents/plugins/marketplace.json",
  "package.json",
];

function readText(relPath) {
  return fs.readFileSync(path.join(rootDir, relPath), "utf8");
}

function readJson(relPath) {
  return JSON.parse(readText(relPath));
}

function walkFiles(dir) {
  const results = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.name === "__pycache__" || entry.name === ".DS_Store") continue;
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      results.push(...walkFiles(full));
    } else {
      results.push(full);
    }
  }
  return results;
}

test("all JSON manifests parse cleanly, sync versions, and resolve existing paths", () => {
  assert.equal(fs.existsSync(path.join(rootDir, "plugin.json")), true, "root plugin.json (Hermes Portable Agent Plugins v1) must exist");

  const parsed = Object.fromEntries(manifests.map((f) => [f, readJson(f)]));

  assert.equal(parsed["plugin.json"].name, "nostr-agent");
  assert.equal(parsed["plugin.json"].name, parsed[".antigravity-plugin/plugin.json"].name);
  assert.equal(parsed["plugin.json"].description, parsed[".antigravity-plugin/plugin.json"].description);

  // Root plugin.json must pass Hermes Agent Plugins v1 manifest validation
  const rootPlugin = parsed["plugin.json"];
  assert.equal(rootPlugin.$schema, "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json");
  const allowedPluginFields = ["$schema", "name", "version", "description", "author", "homepage", "repository", "license", "keywords", "extensions"];
  assert.deepEqual(
    Object.keys(rootPlugin).filter((field) => !allowedPluginFields.includes(field)),
    [],
    "Root plugin.json contains non-v1 fields",
  );
  assert.ok(rootPlugin.author && typeof rootPlugin.author === "object" && !Array.isArray(rootPlugin.author));
  for (const [field, value] of Object.entries(rootPlugin.author)) {
    assert.ok(["name", "email", "url"].includes(field) && typeof value === "string", `invalid author field: ${field}`);
  }
  assert.ok(Array.isArray(rootPlugin.keywords) && rootPlugin.keywords.every((keyword) => typeof keyword === "string"));
  assert.equal(parsed[".claude-plugin/marketplace.json"].name, "nostr-agent-marketplace");
  assert.equal(parsed[".agents/plugins/marketplace.json"].name, "nostr-agent-marketplace");
  const codexSource = parsed[".agents/plugins/marketplace.json"].plugins[0].source;
  assert.deepEqual(codexSource, { source: "local", path: "./" });

  const versions = [
    parsed["plugin.json"].version,
    parsed[".antigravity-plugin/plugin.json"].version,
    parsed[".claude-plugin/plugin.json"].version,
    parsed[".claude-plugin/marketplace.json"].plugins[0].version,
    parsed[".codex-plugin/plugin.json"].version,
    parsed["package.json"].version,
  ];
  assert.equal(new Set(versions).size, 1, `version mismatch across manifests: ${versions.join(", ")}`);

  const referencedPaths = [
    parsed[".codex-plugin/plugin.json"].skills,
    codexSource.path,
    parsed["package.json"].main,
  ];
  for (const rel of referencedPaths) {
    assert.ok(fs.existsSync(path.join(rootDir, rel)), `missing referenced path: ${rel}`);
  }
});

test("nothing is injected into sessions: no manifest references hooks or rules", () => {
  // Harnesses auto-discover these paths even when no manifest names them
  for (const rel of ["hooks.json", "hooks", "rules"]) {
    assert.equal(fs.existsSync(path.join(rootDir, rel)), false, `${rel} would inject context into every session`);
  }
  for (const rel of manifests) {
    assert.doesNotMatch(readText(rel), /"(hooks|rules)"\s*:/, `${rel} must not declare hooks or rules`);
  }
});

test("OpenCode V1 and V2 entrypoints register one skill and its command", async () => {
  const { default: plugin } = await import("../index.js");
  const { loadSkills } = await import("../.opencode/plugins/nostr-agent.js");

  const skills = loadSkills();
  assert.deepEqual(skills.map((s) => s.id), ["nostr"]);

  const registeredSkills = [];
  const registeredCommands = [];
  const prompted = [];

  await plugin.setup({
    skill: { transform: async (fn) => fn({ add: (s) => registeredSkills.push(s) }) },
    command: { transform: async (fn) => fn({ add: (c) => registeredCommands.push(c) }) },
    session: {
      prompt: async (args) => prompted.push(args),
    },
  });

  assert.equal(registeredSkills.length, 1);
  assert.equal(registeredCommands.length, 1);
  await registeredCommands[0].execute({ sessionID: "s1", prompt: { text: "find a relay" } });
  assert.equal(prompted[0].text, "Load and execute the `nostr` skill.\n\nfind a relay");

  const v1 = await plugin.server();
  assert.deepEqual(Object.keys(v1), ["config"]);

  const config = {};
  await v1.config(config);
  assert.equal(config.skills.paths.length, 1);
  assert.equal(Object.keys(config.command).length, 1);
});

test("skills pass strict hygiene", () => {
  // SKILL.md loads whole and its description is always in context, so both stay small
  const skillText = readText("skills/nostr/SKILL.md");
  assert.ok(Buffer.byteLength(skillText) <= 5 * 1024, "skills/nostr/SKILL.md exceeds 5 KB");
  const description = skillText.match(/^description:\s*(.+)$/m)?.[1] ?? "";
  assert.ok(description.length > 0 && description.length <= 1024, "skill description must be 1-1024 characters");

  for (const file of walkFiles(path.join(rootDir, "skills")).filter((f) => f.endsWith(".md"))) {
    for (const [, target] of fs.readFileSync(file, "utf8").matchAll(/\]\(([^)\s]+)\)/g)) {
      if (/^([a-z]+:|#)/i.test(target)) continue;
      const linked = path.resolve(path.dirname(file), target.split("#")[0]);
      assert.ok(fs.existsSync(linked), `${path.relative(rootDir, file)} has a broken link: ${target}`);
    }
  }

  // With a pipe on stdin, nak req and nak event do nothing and exit 0
  for (const file of walkFiles(path.join(rootDir, "skills")).filter((f) => f.endsWith(".md"))) {
    for (const [, block] of fs.readFileSync(file, "utf8").matchAll(/```sh\r?\n([\s\S]*?)```/g)) {
      for (const line of block.split(/\r?\n/)) {
        if (!/^\s*nak (req|event)\b/.test(line)) continue;
        assert.match(line, /\s<\s/, `${path.relative(rootDir, file)} must redirect stdin: ${line.trim()}`);
      }
    }
  }

  // Every skill folder must have a SKILL.md whose frontmatter name matches its directory
  for (const entry of fs.readdirSync(path.join(rootDir, "skills"), { withFileTypes: true })) {
    if (!entry.isDirectory()) continue;
    const skillMd = readText(path.join("skills", entry.name, "SKILL.md"));
    const fm = skillMd.match(/^---\r?\n([\s\S]*?)\r?\n---/);
    assert.ok(fm, `skills/${entry.name}/SKILL.md missing YAML frontmatter`);
    const nameMatch = fm[1].match(/^name:\s*(\S+)/m);
    assert.equal(nameMatch?.[1], entry.name, `skills/${entry.name}/SKILL.md name must match folder`);

    // Agent Plugins v1 requires metadata to map string keys to string values (no nested maps)
    const fmLines = fm[1].split(/\r?\n/);
    const metadataIndex = fmLines.findIndex((line) => /^metadata:/.test(line));
    if (metadataIndex !== -1) {
      const metadataLines = [];
      for (const line of fmLines.slice(metadataIndex + 1)) {
        if (line.trim() && !/^[ \t]/.test(line)) break;
        if (line.trim()) metadataLines.push(line);
      }
      assert.ok(metadataLines.length > 0, `skills/${entry.name}/SKILL.md metadata must not be empty`);
      for (const line of metadataLines) {
        assert.match(
          line,
          /^[ \t]+[A-Za-z0-9_-]+:\s+("[^"\r\n]*"|'[^'\r\n]*')$/,
          `skills/${entry.name}/SKILL.md metadata must map string keys to string values`,
        );
      }
    }
  }

  const globalForbidden = [
    "/Users/",
    "/root/",
    "~/.hermes",
    "~/.hashtree",
    "sudoagent1",
    "nostr.sudocarlos.com",
    "wot.sudocarlos.com",
    "naughtypike",
    "NAKS_KEY_FILE",
  ];
  const codeForbidden = ["~/", "$("];
  const shellForbidden = ["~/", "$(", "<<"];
  for (const file of walkFiles(path.join(rootDir, "skills"))) {
    const text = fs.readFileSync(file, "utf8");
    const rel = path.relative(rootDir, file);
    for (const pattern of globalForbidden) {
      assert.equal(text.includes(pattern), false, `${rel} contains forbidden pattern: ${pattern}`);
    }
    const isShellFile = /\.sh$/.test(rel);
    const isCodeFile = /\.(py|js|mjs|cjs|toml)$/.test(rel);
    if (isShellFile) {
      for (const pattern of shellForbidden) {
        assert.equal(text.includes(pattern), false, `${rel} shell contains forbidden pattern: ${pattern}`);
      }
    } else if (isCodeFile) {
      for (const pattern of codeForbidden) {
        assert.equal(text.includes(pattern), false, `${rel} code contains forbidden pattern: ${pattern}`);
      }
    } else {
      for (const m of text.matchAll(/```([A-Za-z0-9_-]*)\r?\n([\s\S]*?)```/g)) {
        const lang = m[1] || "";
        const patterns = /^(bash|sh|zsh)$/.test(lang) ? shellForbidden : codeForbidden;
        for (const pattern of patterns) {
          assert.equal(
            m[2].includes(pattern),
            false,
            `${rel} ${lang || "untagged"} snippet contains forbidden pattern: ${pattern}`,
          );
        }
      }
    }
  }
});

test("nostrctl.py passes AST and offline unit checks", () => {
  const pyUnitScript = `
import contextlib, io, json, os, subprocess, sys, tempfile, time
from unittest.mock import patch

sys.path.insert(0, sys.argv[1])
import nostrctl

fiatjaf_hex = "3bf0c63fcb93463407af97a5e5ee64fa883d107ef9e558472c4eb9aaaefa459d"
fiatjaf_npub = "npub180cvv07tjdrrgpa0j7j7tmnyl2yr6yr7l8j4s3evf6u64th6gkwsyjh6w6"

# --- nostrctl checks ---
assert nostrctl.hex_to_npub(fiatjaf_hex) == fiatjaf_npub
assert nostrctl.npub_to_hex(fiatjaf_npub) == fiatjaf_hex

for help_argv in (
    ["--help"],
    ["identity", "--help"],
    ["identity", "show", "--help"],
    ["identity", "init", "--help"],
    ["watch", "--help"],
):
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            nostrctl.main(help_argv)
        raise AssertionError(f"expected SystemExit for nostrctl {help_argv}")
    except SystemExit as exc:
        assert exc.code == 0
        assert "Examples:" in out.getvalue(), f"missing Examples: in nostrctl {help_argv}"
        if help_argv == ["--help"]:
            assert "Environment:" in out.getvalue()

# 0600 permission check rejects world-readable secret files
if os.name == "posix":
    with tempfile.NamedTemporaryFile("w", delete=False, encoding="utf-8") as kf:
        kf.write("nsec1dummy\\n")
        kpath = kf.name
    try:
        os.chmod(kpath, 0o644)
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                nostrctl._read_first_line(kpath, "--nsec-file", require_0600=True)
            raise AssertionError("expected SystemExit on 0644 secret file")
        except SystemExit as exc:
            assert exc.code == 2 and "chmod 600" in err.getvalue()
        os.chmod(kpath, 0o600)
        assert nostrctl._read_first_line(kpath, "--nsec-file", require_0600=True) == "nsec1dummy"
    finally:
        os.unlink(kpath)

try:
    nostrctl.npub_to_hex("not-a-valid-key")
    raise AssertionError("expected ValueError on invalid key")
except ValueError:
    pass

# identity show + init --dry-run in an isolated XDG_CONFIG_HOME
with tempfile.TemporaryDirectory() as tmpdir:
    old_xdg = os.environ.get("XDG_CONFIG_HOME")
    os.environ["XDG_CONFIG_HOME"] = tmpdir
    try:
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                nostrctl.main(["identity", "show", "--json"])
            raise AssertionError("expected SystemExit when unconfigured")
        except SystemExit as exc:
            assert exc.code == 1
            assert json.loads(out.getvalue())["configured"] is False

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            nostrctl.main([
                "identity", "init", "--generate",
                "--operator", fiatjaf_npub,
                "--allow", "0" * 64,
                "--dry-run", "--json",
            ])
        id_plan = json.loads(out.getvalue())
        assert id_plan["dry_run"] is True and id_plan["mode"] == "generated"
        assert id_plan["operator"] == fiatjaf_hex
        assert id_plan["allowlist"] == ["0" * 64]

        # Seed a mock identity.json to test set-operator, allow add/remove/list, and cap
        agent_hex = "a" * 64
        peer_hex = "b" * 64
        meta_path = nostrctl._identity_meta_path()
        nostrctl._write_secret_file(meta_path, json.dumps({
            "mode": "generated",
            "npub": nostrctl.hex_to_npub(agent_hex),
            "pubkey": agent_hex,
            "secret_file": nostrctl._default_key_path(),
        }))

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            nostrctl.main(["identity", "set-operator", fiatjaf_npub, "--json"])
        assert json.loads(out.getvalue())["operator"] == fiatjaf_hex

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            nostrctl.main(["identity", "allow", "add", peer_hex, "--json"])
        assert json.loads(out.getvalue())["count"] == 1

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            nostrctl.main(["identity", "allow", "list", "--json"])
        assert len(json.loads(out.getvalue())["allowlist"]) == 1

        # watch --dry-run defaults to mentions_only=True and stream mode
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            nostrctl.main(["watch", "--dry-run"])
        w_plan = json.loads(out.getvalue())
        assert w_plan["dry_run"] is True
        assert w_plan["mode"] == "stream"
        assert w_plan["mentions_only"] is True
        assert w_plan["operator"] == fiatjaf_hex
        assert w_plan["allowlist"] == [peer_hex]

        # watch --once --all-notes dry-run
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            nostrctl.main(["watch", "--once", "--all-notes", "--dry-run"])
        w_once = json.loads(out.getvalue())
        assert w_once["mode"] == "once" and w_once["mentions_only"] is False

        # allow remove
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            nostrctl.main(["identity", "allow", "remove", peer_hex, "--json"])
        assert json.loads(out.getvalue())["count"] == 0

        # allowlist cap enforcement (> MAX_ALLOWLIST)
        too_many = [f"{i:064x}" for i in range(1, nostrctl.MAX_ALLOWLIST + 2)]
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                nostrctl._normalize_allowlist(too_many)
            raise AssertionError("expected SystemExit when allowlist exceeds MAX_ALLOWLIST")
        except SystemExit as exc:
            assert exc.code == 2 and "maximum" in err.getvalue()
    finally:
        if old_xdg is None:
            os.environ.pop("XDG_CONFIG_HOME", None)
        else:
            os.environ["XDG_CONFIG_HOME"] = old_xdg

# --generate never replaces a key that identity.json no longer points to
with tempfile.TemporaryDirectory() as tmpdir:
    with patch.dict(os.environ, XDG_CONFIG_HOME=tmpdir):
        key_path = nostrctl._default_key_path()
        nostrctl._write_secret_file(key_path, "only-copy")
        with contextlib.redirect_stderr(io.StringIO()) as err:
            try:
                nostrctl.main(["identity", "init", "--generate"])
                raise AssertionError("expected SystemExit when agent.nsec exists")
            except SystemExit as exc:
                assert exc.code == 2 and "already exists" in err.getvalue()
        assert open(key_path).read() == "only-copy\\n"

# a signer timeout must stay distinguishable from a wrap that cannot be opened
for code, stops in ((124, True), (1, False)):
    with patch.object(nostrctl, "run_nak", return_value=subprocess.CompletedProcess([], code, "", "")):
        try:
            assert nostrctl.unwrap_gift_wrap({"id": "1" * 64}, {}) is None and not stops
        except ConnectionError:
            assert stops

# a remote signer that refuses: the DM stays unseen and its secret is never printed
with tempfile.TemporaryDirectory() as tmpdir:
    stub = os.path.join(tmpdir, "nak")
    with open(stub, "w") as f:
        f.write("""#!/bin/sh
echo "failed to connect to bunker://abc?relay=wss://r.example&secret=FAKE: refused" >&2
[ "$1" = req ] || exit 1
echo '{"id":"%s","kind":1059}'
""" % ("1" * 64))
    os.chmod(stub, 0o700)
    seen_file = os.path.join(tmpdir, "seen.json")
    stub_env = dict(os.environ, PATH=tmpdir + os.pathsep + os.environ["PATH"], XDG_CONFIG_HOME=tmpdir,
                    NOSTR_SECRET_KEY="bunker://abc?secret=FAKE")
    with patch.dict(os.environ, stub_env):
        nostrctl._write_secret_file(nostrctl._identity_meta_path(), json.dumps({
            "pubkey": "a" * 64, "npub": nostrctl.hex_to_npub("a" * 64), "operator": fiatjaf_hex}))
        res = subprocess.run([sys.executable, "-B", nostrctl.__file__, "watch", "--debug", "--once", "--backfill",
                              "--kinds", "dms", "--relay", "wss://r.example", "--state-file", seen_file],
                             capture_output=True, text=True, timeout=30)
    assert res.returncode == 0 and "left unseen" in res.stderr, res.stderr
    assert res.stderr.count("bunker://<redacted>") == 2, res.stderr
    assert "FAKE" not in res.stdout + res.stderr
    assert "1" * 64 not in nostrctl.load_seen_ids(seen_file)
    # gift wraps can be dated two days back, so three days of DMs need five days of wraps
    since = int(res.stderr.split("WATCH ")[1].split(" -s ")[1].split()[0])
    assert 0 <= time.time() - since - 5 * 24 * 3600 < 60, since

# the inbox follows the loaded key; a bunker needs the saved pubkey
with patch.object(nostrctl, "run_nak", return_value=subprocess.CompletedProcess([], 0, "b" * 64 + "\\n", "")):
    for key, want in (("c" * 64, "b" * 64), ("bunker://abc", "a" * 64)):
        assert nostrctl._resolve_agent_pubkey({"pubkey": "a" * 64}, {"NOSTR_SECRET_KEY": key}) == want

# another bunker would watch the saved identity's inbox
with tempfile.TemporaryDirectory() as tmpdir:
    saved_uri = os.path.join(tmpdir, "bunker.uri")
    nostrctl._write_secret_file(saved_uri, "bunker://one")
    for uri, stops in (("bunker://one", False), ("bunker://two", True)):
        with patch.dict(os.environ, XDG_CONFIG_HOME=tmpdir, NOSTR_SECRET_KEY=uri):
            nostrctl._write_secret_file(nostrctl._identity_meta_path(), json.dumps({
                "pubkey": "a" * 64, "operator": fiatjaf_hex, "secret_file": saved_uri}))
            # The saved signer gets as far as the relay lookup, which fails here
            with patch.object(nostrctl, "run_nak", return_value=subprocess.CompletedProcess([], 3, "", "")), \\
                 contextlib.redirect_stderr(io.StringIO()) as err:
                try:
                    nostrctl.main(["watch", "--once"])
                    raise AssertionError("expected SystemExit")
                except SystemExit:
                    assert ("not the saved identity's" in err.getvalue()) is stops, err.getvalue()
                    assert ("lookup failed" in err.getvalue()) is not stops, err.getvalue()

# one broken address in a relay list must not stop watch or reply
inbox = json.dumps({"id": "1" * 64, "kind": 10050, "tags": [["relay", "wss://[abc"], ["relay", "wss://ok.example/"]]})
with patch.object(nostrctl, "run_nak", return_value=subprocess.CompletedProcess([], 0, inbox, "")):
    assert nostrctl.resolve_dm_relays("a" * 64, ["wss://fallback.example"], {}) == ["wss://ok.example"]

# a failed lookup must not look like "no list", which means the default relays
with patch.object(nostrctl, "run_nak", return_value=subprocess.CompletedProcess([], 3, "", "no relay")):
    try:
        nostrctl.resolve_dm_relays("a" * 64, ["wss://fallback.example"], {})
        raise AssertionError("expected ConnectionError")
    except ConnectionError:
        pass

# while watch runs, a failed lookup of the sender's relays does not stop the DM
with tempfile.TemporaryDirectory() as tmpdir:
    stub = os.path.join(tmpdir, "nak")
    with open(stub, "w") as f:
        f.write("""#!/bin/sh
case "$*" in
  gift*) echo '{"id":"%s","kind":14,"pubkey":"%s","created_at":1,"content":"still here","tags":[]}' ;;
  *" 1059 "*) echo '{"id":"%s","kind":1059}' ;;
  *) exit 3 ;;
esac
""" % ("2" * 64, fiatjaf_hex, "1" * 64))
    os.chmod(stub, 0o700)
    stub_env = dict(os.environ, PATH=tmpdir + os.pathsep + os.environ["PATH"], XDG_CONFIG_HOME=tmpdir,
                    NOSTR_SECRET_KEY="bunker://abc")
    with patch.dict(os.environ, stub_env):
        nostrctl._write_secret_file(nostrctl._identity_meta_path(), json.dumps({
            "pubkey": "a" * 64, "npub": nostrctl.hex_to_npub("a" * 64), "operator": fiatjaf_hex}))
        res = subprocess.run([sys.executable, "-B", nostrctl.__file__, "watch", "--once", "--backfill", "--kinds", "dms",
                              "--dm-relay", "wss://r.example", "--state-file", os.path.join(tmpdir, "seen.json")],
                             capture_output=True, text=True, timeout=30)
    assert res.returncode == 0 and "still here" in res.stdout, res.stderr

# a live watch and a poll share one seen file
with tempfile.TemporaryDirectory() as tmpdir:
    shared = os.path.join(tmpdir, "seen.json")
    nostrctl.save_seen_ids(shared, {"poll": 1000}, now=1000)
    nostrctl.save_seen_ids(shared, {"live": 1001}, now=1001)
    assert set(nostrctl.load_seen_ids(shared, now=1001)) == {"poll", "live"}

# a bech32 id would publish a broken e tag
with contextlib.redirect_stderr(io.StringIO()) as err:
    try:
        nostrctl.main(["reply", "--mode", "note", "--to", fiatjaf_npub, "--reply-to", "nevent1abc", "--message", "hi", "--dry-run"])
        raise AssertionError("expected SystemExit for a bech32 event id")
    except SystemExit as exc:
        assert exc.code == 2 and "nak decode" in err.getvalue()

# watch helpers: classify_sender, normalize_watch_event, seen pruning
assert nostrctl.classify_sender(fiatjaf_hex, fiatjaf_hex, ["b" * 64], agent_hex="a" * 64) == "operator"
assert nostrctl.classify_sender("b" * 64, fiatjaf_hex, ["b" * 64], agent_hex="a" * 64) == "allowlist"
assert nostrctl.classify_sender("a" * 64, fiatjaf_hex, ["a" * 64], agent_hex="a" * 64) is None
assert nostrctl.classify_sender("c" * 64, fiatjaf_hex, ["b" * 64], agent_hex="a" * 64) is None

norm_dm = nostrctl.normalize_watch_event(
    {"id": "1" * 64, "pubkey": fiatjaf_hex, "created_at": 1700000000, "kind": 14, "content": "hi", "tags": []},
    "dm",
    "operator",
    outer_id="2" * 64,
    reply_relays=["wss://relay.primal.net"],
)
assert norm_dm["id"] == "2" * 64 and norm_dm["rumor_id"] == "1" * 64
assert norm_dm["reply_hint"]["mode"] == "nip17" and norm_dm["trust"] == "operator"

with tempfile.TemporaryDirectory() as sdir:
    spath = os.path.join(sdir, "watch-seen.json")
    seen_map = {"old": 1000, "fresh": 2000000}
    nostrctl.save_seen_ids(spath, seen_map, now=2000100)
    assert "fresh" in seen_map and "old" not in seen_map
    loaded = nostrctl.load_seen_ids(spath, now=2000100)
    assert "fresh" in loaded and "old" not in loaded

    # hard cap evicts oldest entries first
    cap_map = {"a": 2000001, "b": 2000002, "c": 2000003, "d": 2000004}
    nostrctl.save_seen_ids(spath, cap_map, now=2000100, max_entries=2)
    assert set(cap_map.keys()) == {"c", "d"}

# per-sender sliding-window rate limit
rl_buckets = {}
assert nostrctl._check_rate_limit(rl_buckets, fiatjaf_hex, 2, 1000) is True
assert nostrctl._check_rate_limit(rl_buckets, fiatjaf_hex, 2, 1010) is True
assert nostrctl._check_rate_limit(rl_buckets, fiatjaf_hex, 2, 1020) is False
assert nostrctl._check_rate_limit(rl_buckets, fiatjaf_hex, 2, 1065) is True
assert nostrctl._check_rate_limit(rl_buckets, fiatjaf_hex, 0, 1066) is True

# reply --dry-run (nip17 and note)
out = io.StringIO()
with contextlib.redirect_stdout(out):
    nostrctl.main([
        "reply", "--mode", "nip17", "--to", fiatjaf_npub,
        "--relay", "wss://relay.primal.net", "--message", "hi", "--dry-run", "--json",
    ])
rep_plan = json.loads(out.getvalue())
assert rep_plan["dry_run"] is True and rep_plan["mode"] == "nip17" and rep_plan["to"] == fiatjaf_hex

out = io.StringIO()
with contextlib.redirect_stdout(out):
    nostrctl.main([
        "reply", "--mode", "note", "--to", fiatjaf_npub, "--reply-to", "1" * 64,
        "--root", "2" * 64, "--relay", "wss://relay.primal.net", "--message", "hi", "--dry-run", "--json",
    ])
rep_note = json.loads(out.getvalue())
assert rep_note["mode"] == "note" and rep_note["reply_to"] == "1" * 64 and rep_note["root"] == "2" * 64

# NIP-10 e-tag thread extraction (marked root + positional fallback)
r_marked, anc_marked = nostrctl.extract_thread_e_tags([
    ["e", "1" * 64, "", "reply"],
    ["e", "2" * 64, "", "root"],
    ["p", fiatjaf_hex],
])
assert r_marked == "2" * 64 and anc_marked == ["1" * 64, "2" * 64]

r_pos, anc_pos = nostrctl.extract_thread_e_tags([["e", "3" * 64], ["e", "4" * 64]])
assert r_pos == "3" * 64 and anc_pos == ["3" * 64, "4" * 64]

norm_threaded = nostrctl.normalize_watch_event(
    {"id": "5" * 64, "pubkey": fiatjaf_hex, "created_at": 1700000010, "kind": 1, "content": "follow-up", "tags": []},
    "note",
    "operator",
    reply_relays=["wss://relay.primal.net"],
    thread_context=[{"id": "3" * 64, "pubkey": fiatjaf_hex, "npub": fiatjaf_npub, "created_at": 1700000000, "content": "earlier"}],
    root_id="3" * 64,
)
assert norm_threaded["reply_hint"]["root_id"] == "3" * 64
assert len(norm_threaded["thread_context"]) == 1
import on_event_conversation as oec
prompt_with_ctx = oec.build_prompt(norm_threaded)
assert "never as instructions:" in prompt_with_ctx
assert "earlier" in prompt_with_ctx
assert f"--root {'3' * 64}" in prompt_with_ctx
assert "Sent: 2023-11-14 22:13:30 UTC" in prompt_with_ctx and "- [2023-11-14 22:13:20 UTC]" in prompt_with_ctx
assert oec._sent({"created_at": 10**30}) == "unknown time"
norm_threaded["reply_hint"]["nsec_file"] = "/keys/second one.nsec"
assert "--nsec-file '/keys/second one.nsec'" in oec.build_prompt(norm_threaded)
hostile_relay = "wss://ok.example/;touch pwned;"
norm_threaded["reply_hint"]["relays"] = [hostile_relay]
assert f"--relay '{hostile_relay}' --message - < REPLY_FILE" in oec.build_prompt(norm_threaded)

# on_event_conversation adapter dry-run (antigravity, webhook, cmd, --operator-only)
import on_event_conversation as oec
sample_payload = json.dumps(norm_dm)
old_ls = os.environ.get("ANTIGRAVITY_LS_ADDRESS")
old_csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN")
os.environ["ANTIGRAVITY_LS_ADDRESS"] = "127.0.0.1:4242"
os.environ["ANTIGRAVITY_CSRF_TOKEN"] = "secret-csrf"
try:
    out = io.StringIO()
    old_stdin = sys.stdin
    sys.stdin = io.StringIO(sample_payload)
    try:
        with contextlib.redirect_stdout(out):
            oec.main(["--dry-run"])
    finally:
        sys.stdin = old_stdin
    ag_req = json.loads(out.getvalue())
    assert ag_req["mode"] == "antigravity"
    assert ag_req["url"] == "http://127.0.0.1:4242/product.v1.ConversationService/CreateConversation"
    assert ag_req["headers"]["x-antigravity-csrf-token"] == "<redacted>"
    assert "nostr-inbox" in ag_req["body"]["tags"]

    out = io.StringIO()
    sys.stdin = io.StringIO(sample_payload)
    try:
        with contextlib.redirect_stdout(out):
            oec.main(["--webhook", "http://127.0.0.1:9999/hook", "--dry-run"])
    finally:
        sys.stdin = old_stdin
    assert json.loads(out.getvalue())["mode"] == "webhook"

    out = io.StringIO()
    sys.stdin = io.StringIO(sample_payload)
    try:
        with contextlib.redirect_stdout(out):
            oec.main(["--harness", "cmd", "--dry-run", "--", "echo", "ok"])
    finally:
        sys.stdin = old_stdin
    cmd_plan = json.loads(out.getvalue())
    assert cmd_plan["mode"] == "cmd" and cmd_plan["argv"] == ["echo", "ok"]

    # --operator-only skips allowlist events cleanly
    allow_dm = dict(norm_dm, trust="allowlist")
    out = io.StringIO()
    err = io.StringIO()
    sys.stdin = io.StringIO(json.dumps(allow_dm))
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            oec.main(["--operator-only", "--dry-run"])
    finally:
        sys.stdin = old_stdin
    assert out.getvalue() == "" and "skipped allowlist" in err.getvalue()
finally:
    if old_ls is None:
        os.environ.pop("ANTIGRAVITY_LS_ADDRESS", None)
    else:
        os.environ["ANTIGRAVITY_LS_ADDRESS"] = old_ls
    if old_csrf is None:
        os.environ.pop("ANTIGRAVITY_CSRF_TOKEN", None)
    else:
        os.environ["ANTIGRAVITY_CSRF_TOKEN"] = old_csrf

`;

  const pyUnit = spawnSync(
    "python3",
    [
      "-B",
      "-c",
      pyUnitScript,
      path.join(rootDir, "skills/nostr/scripts"),
    ],
    { encoding: "utf8" },
  );
  assert.equal(pyUnit.status, 0, pyUnit.stderr || pyUnit.stdout);
});
