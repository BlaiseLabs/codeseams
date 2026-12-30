#!/usr/bin/env node
// Start the Seams program for this platform, with the Node running this file to read JS and TS.
"use strict";

const { spawnSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

const BUILT = ["darwin-arm64", "linux-arm64", "linux-x64", "win32-x64"];
const TOOL_ERROR = 2;

function executable() {
  const target = `${process.platform}-${process.arch}`;
  const wanted = `codeseams-${target.replace("win32", "windows")}`;
  const name = process.platform === "win32" ? "seams.exe" : path.join("bin", "seams");
  let folder;
  try {
    folder = path.join(path.dirname(require.resolve(`${wanted}/package.json`)), "runtime");
  } catch {
    const known = BUILT.includes(target)
      ? `Its package ${wanted} is missing, so reinstall without --omit=optional.`
      : `Seams has builds for ${BUILT.join(", ")}.`;
    fail(`Seams has no program for ${target} in this install. ${known}`);
  }
  const file = path.join(folder, name);
  if (process.platform !== "win32") {
    try {
      fs.chmodSync(file, 0o755);
    } catch {
      // A read-only install keeps the mode npm gave it.
    }
  }
  return { file, start: path.join(folder, "start.py") };
}

function fail(message) {
  process.stderr.write(`${message}\n`);
  process.exit(TOOL_ERROR);
}

function main() {
  const { file, start } = executable();
  const env = {
    ...process.env,
    SEAMS_NODE: process.env.SEAMS_NODE || process.execPath,
    SEAMS_JS_HELPER: process.env.SEAMS_JS_HELPER || path.join(__dirname, "..", "helper", "helper.mjs"),
  };
  const result = spawnSync(file, ["-I", start, ...process.argv.slice(2)], { stdio: "inherit", env });
  if (result.error) {
    fail(`Seams could not start ${file}: ${result.error.message}`);
  }
  if (result.signal) {
    process.kill(process.pid, result.signal);
  }
  process.exit(result.status ?? TOOL_ERROR);
}

main();
