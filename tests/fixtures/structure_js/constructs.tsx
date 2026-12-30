/** Constructs whose cognitive complexity differs between JavaScript, TypeScript and Python, each with its score. */

// 1. A ternary adds one plus nesting.
export function ternary(x: boolean): number {
  return x ? 1 : 2;
}

// 3. A ternary inside an if adds two.
export function nestedTernary(a: boolean, b: boolean): number {
  if (a) {
    return b ? 1 : 2;
  }
  return 0;
}

// 1. A run of ?? is one sequence, like a run of && or ||.
export function nullish(a?: number, b?: number, c = 0): number {
  return a ?? b ?? c;
}

// 2. Switching operators starts a new sequence.
export function mixed(a: boolean, b: boolean, c: boolean): boolean {
  return (a && b) || c;
}

// 0. Optional chaining adds nothing.
export function optionalChain(a?: { b?: { c?: number } }): number | undefined {
  return a?.b?.c;
}

// 3. A switch nested in a loop adds two.
export function switchInLoop(items: number[]): number {
  let total = 0;
  for (const item of items) {
    switch (item) {
      case 1:
        total += 1;
        break;
      default:
        total += 2;
    }
  }
  return total;
}

// 3. if, else if and else add one each.
export function elseIfElse(x: number): string {
  if (x > 0) {
    return "up";
  } else if (x < 0) {
    return "down";
  } else {
    return "flat";
  }
}

// 3. catch adds one, an if inside it adds two, try and finally add nothing.
export function tryCatchFinally(work: () => void, log: boolean): void {
  try {
    work();
  } catch (error) {
    if (log) {
      console.log(error);
    }
  } finally {
    console.log("done");
  }
}

// 2. Direct recursion adds one.
export function factorial(n: number): number {
  return n <= 1 ? 1 : n * factorial(n - 1);
}

// 2. An anonymous callback adds nesting and counts toward its function.
export function eachTruthy(items: unknown[]): void {
  items.forEach((item) => {
    if (item) {
      console.log(item);
    }
  });
}

// 0. A conditional type is not control flow.
type Pick1<X> = X extends string ? 1 : 2;
export const pick: Pick1<string> = 1;

// 1. A && inside JSX is one sequence.
export function Banner(props: { show: boolean }) {
  return <div>{props.show && <span>Hello</span>}</div>;
}
