/** Functions with every kind of name the facts list. */
export default function () {
  return 1;
}

class Parser {
  constructor(text) {
    this.text = text;
  }

  read() {
    return this.text;
  }

  get size() {
    return this.text.length;
  }

  onClick = () => this.read();
}

const api = {
  get() {
    return 1;
  },
  put: function () {
    return 2;
  },
};

const arrow = (x) => x;

function outer() {
  function inner() {
    return 1;
  }
  return inner();
}

module.exports.helper = function () {
  return 3;
};

describe("parser", () => {
  return 4;
});
