/** The worked examples from the SonarSource Cognitive Complexity whitepaper, ported to TypeScript. */

// Whitepaper score 7.
export function sumOfPrimes(max: number): number {
  let total = 0;
  OUT: for (let i = 1; i <= max; ++i) {
    for (let j = 2; j < i; ++j) {
      if (i % j === 0) {
        continue OUT;
      }
    }
    total += i;
  }
  return total;
}

// Whitepaper score 1.
export function getWords(number: number): string {
  switch (number) {
    case 1:
      return "one";
    case 2:
      return "a couple";
    case 3:
      return "a few";
    default:
      return "lots";
  }
}

// Whitepaper score 9.
export function myMethod(condition1: boolean, condition2: boolean): unknown {
  try {
    if (condition1) {
      for (let i = 0; i < 10; i++) {
        while (condition2) {
          condition2 = false;
        }
      }
    }
  } catch (error: unknown) {
    if (condition2) {
      return error;
    }
  }
  return null;
}

// Whitepaper score 2. The lambda adds nesting and its if counts toward myMethod2.
export function myMethod2(condition1: boolean): () => number {
  const r = (): number => {
    if (condition1) {
      return 1;
    }
    return 0;
  };
  return r;
}
