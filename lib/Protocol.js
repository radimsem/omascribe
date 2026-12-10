.pragma library

function hello() {
  return { t: "hello", v: 1 }
}

function encode(message) {
  return JSON.stringify(message) + "\n"
}

function decode(line) {
  if (typeof line !== "string") return null
  var trimmed = line.trim()
  if (trimmed === "") return null
  try {
    var parsed = JSON.parse(trimmed)
    return parsed && typeof parsed === "object" ? parsed : null
  } catch (e) {
    return null
  }
}
