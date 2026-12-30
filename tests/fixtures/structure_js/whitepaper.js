/** The worked examples from the SonarSource Cognitive Complexity whitepaper, ported to JavaScript. */

// Whitepaper score 7.
function sumOfPrimes(max) {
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
function getWords(number) {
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
function myMethod(condition1, condition2) {
  try {
    if (condition1) {
      for (let i = 0; i < 10; i++) {
        while (condition2) {
          condition2 = false;
        }
      }
    }
  } catch (error) {
    if (condition2) {
      return error;
    }
  }
  return null;
}

// Whitepaper score 2. The lambda adds nesting and its if counts toward myMethod2.
function myMethod2(condition1) {
  const r = () => {
    if (condition1) {
      return 1;
    }
    return 0;
  };
  return r;
}

module.exports = { sumOfPrimes, getWords, myMethod, myMethod2 };
