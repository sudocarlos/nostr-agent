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

test("nostr_agent.py has the plugin's version, checks its arguments, and has no leftovers of the old scripts", () => {
  const script = path.join(rootDir, "skills/nostr/scripts/nostr_agent.py");
  const run = (...args) => spawnSync("python3", ["-B", script, ...args], { encoding: "utf8" });
  assert.equal(run("--version").stdout.trim(), `nostr_agent ${readJson("plugin.json").version}`);
  assert.equal(run("--help").status, 0);
  assert.equal(run().status, 2);
  for (const args of [["--days", "soon"], ["--days"], ["--timeout", "0"], ["--relay", "--auth"], ["--re", "wss://x"], ["extra"]]) {
    assert.equal(run("inbox", "list", ...args).status, 2, `inbox list ${args.join(" ")} must exit 2`);
  }
  for (const file of [...walkFiles(path.join(rootDir, "skills")), path.join(rootDir, "README.md"), path.join(rootDir, "CONTRIBUTING.md")]) {
    assert.doesNotMatch(fs.readFileSync(file, "utf8"), /nostrctl|on_event_conversation|inbox\.sh/, path.relative(rootDir, file));
  }
});

test("a failed key load never falls back to nak's default key", () => {
  for (const file of walkFiles(path.join(rootDir, "skills"))) {
    const text = fs.readFileSync(file, "utf8");
    const loads = text.match(/^.*read -r NOSTR_SECRET_KEY/gm) ?? [];
    const guarded = text.match(/^ *export NOSTR_SECRET_KEY=\r?\n.*read -r NOSTR_SECRET_KEY/gm) ?? [];
    assert.equal(loads.length, guarded.length, `${path.relative(rootDir, file)} must set NOSTR_SECRET_KEY= right before reading it`);
  }
});
