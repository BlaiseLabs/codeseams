/** Answer one Seams request read as JSON on standard input, writing JSON to standard output. */
import { readModulePaths } from "./folder_move.mjs";
import { moveModule } from "./move.mjs";
import { readPackageModule, rewritePackage } from "./package.mjs";
import { readPackageFacts } from "./packages.mjs";
import { readPlanFacts } from "./plan.mjs";
import { readProofFacts } from "./proof.mjs";
import { readScoreFacts } from "./score.mjs";
import { readStructure } from "./structure.mjs";
import { splitClass } from "./split_class.mjs";
import { readSplitFacts, usedInPart } from "./split_facts.mjs";
import { checkPieces, checkSplit } from "./split_check.mjs";

const COMMANDS = {
  structure: (request) => readStructure(request.files ?? []),
  score: (request) => readScoreFacts(request.files ?? []),
  plan: (request) => readPlanFacts(request.files ?? []),
  move: (request) => moveModule(request),
  proof: (request) => readProofFacts(request.files ?? [], request.names ?? {}),
  packages: (request) => readPackageFacts(request.files ?? []),
  package_module: (request) => readPackageModule(request),
  split_facts: (request) => readSplitFacts(request),
  split_used_in_part: (request) => ({ partial: usedInPart(request) }),
  split_class: (request) => splitClass(request),
  split_check: (request) => checkSplit(request),
  split_check_pieces: (request) => checkPieces(request),
  module_paths: (request) => readModulePaths(request.files ?? []),
  package_rewrite: (request) => rewritePackage(request),
};

async function readInput() {
  const chunks = [];
  for await (const chunk of process.stdin) {
    chunks.push(chunk);
  }
  return Buffer.concat(chunks).toString("utf8");
}

async function main() {
  const request = JSON.parse(await readInput());
  const command = COMMANDS[request.command];
  if (!command) {
    throw new Error(`unknown command ${JSON.stringify(request.command)}`);
  }
  process.stdout.write(JSON.stringify(command(request)));
}

main().catch((error) => {
  process.stdout.write(JSON.stringify({ error: String(error?.message ?? error) }));
  process.exitCode = 1;
});
