/** Score one JavaScript or TypeScript function with SonarSource cognitive complexity. */
import { ts } from "ts-morph";

const K = ts.SyntaxKind;
const LOGICAL = new Set([K.AmpersandAmpersandToken, K.BarBarToken, K.QuestionQuestionToken]);
const LOOP_KINDS = [K.ForStatement, K.ForInStatement, K.ForOfStatement, K.WhileStatement, K.DoStatement];

export const FUNCTION_KINDS = new Set([
  K.FunctionDeclaration,
  K.FunctionExpression,
  K.ArrowFunction,
  K.MethodDeclaration,
  K.Constructor,
  K.GetAccessor,
  K.SetAccessor,
]);

/** The parts of a structure that sit one nesting level deeper than the structure itself. */
const NESTED_PARTS = new Map([
  ...LOOP_KINDS.map((kind) => [kind, (node) => [node.statement]]),
  [K.SwitchStatement, (node) => [node.caseBlock]],
  [K.CatchClause, (node) => [node.block]],
  [K.ConditionalExpression, (node) => [node.whenTrue, node.whenFalse]],
]);

/**
 * Return the cognitive complexity of a function node.
 * Functions and classes inside it add one nesting level and count toward it, as the whitepaper says.
 */
export function cognitiveComplexity(fn, name) {
  const state = { score: 0, name };
  ts.forEachChild(fn, (child) => visit(child, 0, state));
  return state.score;
}

function visit(node, nesting, state) {
  if (node.kind === K.IfStatement) {
    visitIf(node, nesting, state, false);
  } else if (NESTED_PARTS.has(node.kind)) {
    visitStructure(node, nesting, state, NESTED_PARTS.get(node.kind)(node));
  } else if (FUNCTION_KINDS.has(node.kind) || ts.isClassLike(node)) {
    ts.forEachChild(node, (child) => visit(child, nesting + 1, state));
  } else if (isLogical(node)) {
    visitLogical(node, nesting, state);
  } else {
    state.score += flatIncrement(node, state.name);
    ts.forEachChild(node, (child) => visit(child, nesting, state));
  }
}

function visitStructure(node, nesting, state, parts) {
  state.score += 1 + nesting;
  ts.forEachChild(node, (child) => visit(child, parts.includes(child) ? nesting + 1 : nesting, state));
}

/** An `else if` adds one with no nesting bonus, and an `else` adds one. */
function visitIf(node, nesting, state, isElseIf) {
  state.score += isElseIf ? 1 : 1 + nesting;
  visit(node.expression, nesting, state);
  visit(node.thenStatement, nesting + 1, state);
  const otherwise = node.elseStatement;
  if (otherwise && otherwise.kind === K.IfStatement) {
    visitIf(otherwise, nesting, state, true);
  } else if (otherwise) {
    state.score += 1;
    visit(otherwise, nesting + 1, state);
  }
}

function isLogical(node) {
  return node.kind === K.BinaryExpression && LOGICAL.has(node.operatorToken.kind);
}

/** Each run of like logical operators adds one, so `a && b && c` adds 1 and `a && b || c` adds 2. */
function visitLogical(node, nesting, state) {
  const operators = [];
  const operands = [];
  flatten(node, operators, operands);
  state.score += operators.filter((operator, index) => operator !== operators[index - 1]).length;
  operands.forEach((operand) => visit(operand, nesting, state));
}

function flatten(node, operators, operands) {
  const inner = unwrap(node);
  if (!isLogical(inner)) {
    operands.push(node);
    return;
  }
  flatten(inner.left, operators, operands);
  operators.push(inner.operatorToken.kind);
  flatten(inner.right, operators, operands);
}

function unwrap(node) {
  return node.kind === K.ParenthesizedExpression ? unwrap(node.expression) : node;
}

/** Labelled jumps and direct recursion add one each, with no nesting bonus. */
function flatIncrement(node, name) {
  if ((node.kind === K.BreakStatement || node.kind === K.ContinueStatement) && node.label) {
    return 1;
  }
  return node.kind === K.CallExpression && callsItself(node.expression, name) ? 1 : 0;
}

function callsItself(callee, name) {
  if (!name) {
    return false;
  }
  if (callee.kind === K.Identifier) {
    return callee.text === name;
  }
  return callee.kind === K.PropertyAccessExpression && callee.expression.kind === K.ThisKeyword
    && callee.name.text === name;
}
