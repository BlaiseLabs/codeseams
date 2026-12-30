// Print a report line.
const strings = require("./strings");
const { upper } = require("./strings");
const greet = require("./greet.cjs");

function report(text) {
  return greet() + strings.lower(upper(text));
}

module.exports = { report };
