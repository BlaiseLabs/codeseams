// Change the case of text.
exports.upper = function (text) {
  return text.toUpperCase();
};

module.exports.lower = (text) => exports.upper(text).toLowerCase();
