.pragma library

function delay(failures) {
  var n = Math.max(1, Number(failures) || 1)
  return Math.min(3000, 250 * n)
}
