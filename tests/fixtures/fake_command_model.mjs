// Answer Seams prompts on stdin like fake_command_model.py, with Node alone, for the npm install's tests.
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";

function planAnswer(prompt) {
  const count = Number(prompt.split("Write ")[1].split(/\s+/)[0]);
  const names = JSON.parse(prompt.split("\nDEFINITIONS\n")[1].split("\nSOURCE\n")[0]);
  const questions = [];
  for (let index = 0; index < count; index += 1) {
    const name = names[index % names.length];
    const token = createHash("sha256").update(`${name}/${index}`).digest("hex").slice(0, 8);
    questions.push({ question: `How does case ${token} behave?`, definition: name });
  }
  return `Here are your questions.\n${JSON.stringify({ questions })}`;
}

function guessAnswer(prompt) {
  const tree = prompt.split("\nFILES\n")[1].split("\nQUESTION\n")[0];
  return JSON.stringify({ files: [Number(tree.split("\n")[0].split(" ")[0])] });
}

const prompt = readFileSync(0, "utf8");
console.log(prompt.includes("\nDEFINITIONS\n") ? planAnswer(prompt) : guessAnswer(prompt));
