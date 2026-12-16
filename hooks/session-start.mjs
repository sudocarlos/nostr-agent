#!/usr/bin/env node
// SessionStart rule injector for Antigravity, Claude Code, and Codex (zero dependencies).
// Antigravity already auto-loads rules/AGENTS.md, so it receives only harnesses/antigravity/AGENTS.md.
// Claude Code and Codex receive composed rules/AGENTS.md + harnesses/<harness>/AGENTS.md.

import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const SUPPORTED_HARNESSES = new Set(["antigravity", "claude-code", "codex"]);

const harness = process.argv[2];
if (!SUPPORTED_HARNESSES.has(harness)) {
  process.stderr.write("Usage: session-start.mjs <antigravity|claude-code|codex>\n");
  process.exit(1);
}

const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const coreRulesPath = path.join(repoRoot, "rules", "AGENTS.md");
const harnessRulesPath = path.join(repoRoot, "harnesses", harness, "AGENTS.md");

function readTrimmed(filePath) {
  try {
    return fs.readFileSync(filePath, "utf8").trim();
  } catch (err) {
    process.stderr.write(`Failed to read ${filePath}: ${err.message}\n`);
    process.exit(1);
  }
}

const harnessRules = readTrimmed(harnessRulesPath);
let payload;

if (harness === "antigravity") {
  payload =
    JSON.stringify({
      injectSteps: [
        {
          systemMessage: {
            systemMessage: harnessRules,
          },
        },
      ],
    }) + "\n";
} else {
  const composed = `${readTrimmed(coreRulesPath)}\n\n${harnessRules}`;
  payload =
    JSON.stringify({
      hookSpecificOutput: {
        hookEventName: "SessionStart",
        additionalContext: composed,
      },
    }) + "\n";
}

process.stdout.on("error", (err) => {
  if (err.code === "EPIPE") process.exit(0);
  throw err;
});
process.stdout.write(payload);
