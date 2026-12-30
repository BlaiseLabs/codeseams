// Type-check the shop with the ts-morph module named by SEAMS_TS_MORPH, and fail on any error.
import { pathToFileURL } from "node:url";

const { Project } = await import(pathToFileURL(process.env.SEAMS_TS_MORPH).href);
const project = new Project({ tsConfigFilePath: "tsconfig.json" });
const problems = project.getPreEmitDiagnostics();
if (problems.length > 0) {
  console.error(project.formatDiagnosticsWithColorAndContext(problems));
  process.exit(1);
}
console.log(`types ok in ${project.getSourceFiles().length} files`);
