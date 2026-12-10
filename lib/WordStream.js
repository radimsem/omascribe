.pragma library

var APPEND_CADENCE_MS = 60
var REVISE_HOLD_MS = 700

function tokenize(text) {
  if (typeof text !== "string") return []
  var trimmed = text.trim()
  if (trimmed === "") return []
  return trimmed.split(/\s+/)
}

function createStabilizer() {
  return {
    shownCommitted: "",
    shownPartial: "",
    pendingPartial: "",
    pendingKind: "",
    pendingSinceMs: 0,
    lastAppliedMs: 0
  }
}

// Keep already-displayed partial words frozen while speaking; append only new
// trailing words so the reader's eyes never get disrupted mid-sentence.
// Refinements to earlier partial words wait for a 550 ms pause or a commit.
function stabilize(state, committedText, partialText, nowMs, forceFlush) {
  var st = state || createStabilizer()
  var committed = typeof committedText === "string" ? committedText.trim() : ""
  var partial = typeof partialText === "string" ? partialText.trim() : ""

  if (forceFlush || committed !== st.shownCommitted) {
    st.shownCommitted = committed
    st.shownPartial = partial
    st.pendingPartial = partial
    st.pendingKind = ""
    st.pendingSinceMs = 0
    st.lastAppliedMs = nowMs
    return { state: st, changed: true, committed: st.shownCommitted, partial: st.shownPartial }
  }

  if (partial === st.shownPartial) {
    st.pendingPartial = partial
    st.pendingKind = ""
    st.pendingSinceMs = 0
    return { state: st, changed: false, committed: st.shownCommitted, partial: st.shownPartial }
  }

  var shownTokens = tokenize(st.shownPartial)
  var nextTokens = tokenize(partial)
  var changed = false

  if (nextTokens.length > shownTokens.length) {
    // Freeze the displayed prefix and only append newly arriving tail words.
    var merged = shownTokens.concat(nextTokens.slice(shownTokens.length)).join(" ")
    var hasPrefixRevision = false
    for (var i = 0; i < shownTokens.length; i++) {
      if (shownTokens[i] !== nextTokens[i]) {
        hasPrefixRevision = true
        break
      }
    }

    if (st.lastAppliedMs === 0 || (nowMs - st.lastAppliedMs) >= APPEND_CADENCE_MS) {
      st.shownPartial = merged
      st.lastAppliedMs = nowMs
      changed = true
      if (hasPrefixRevision) {
        st.pendingPartial = partial
        st.pendingKind = "revise"
        st.pendingSinceMs = nowMs
      } else {
        st.pendingPartial = partial
        st.pendingKind = ""
        st.pendingSinceMs = 0
      }
    } else {
      st.pendingPartial = partial
      st.pendingKind = "append"
      if (st.pendingSinceMs === 0) st.pendingSinceMs = nowMs
    }
    return { state: st, changed: changed, committed: st.shownCommitted, partial: st.shownPartial }
  }

  // In-place refinement or shrink (no new words): hold until stable for REVISE_HOLD_MS.
  if (partial !== st.pendingPartial || st.pendingKind !== "revise") {
    st.pendingPartial = partial
    st.pendingKind = "revise"
    st.pendingSinceMs = nowMs
    return { state: st, changed: false, committed: st.shownCommitted, partial: st.shownPartial }
  }

  if ((nowMs - st.pendingSinceMs) >= REVISE_HOLD_MS) {
    st.shownPartial = partial
    st.pendingKind = ""
    st.pendingSinceMs = 0
    st.lastAppliedMs = nowMs
    changed = true
  }

  return { state: st, changed: changed, committed: st.shownCommitted, partial: st.shownPartial }
}

// Advance a staged partial update on the UI frame clock once its cadence or hold elapses.
function tickStabilizer(state, nowMs) {
  var st = state
  if (!st || !st.pendingKind) return null
  if (st.pendingKind === "append" && (nowMs - st.lastAppliedMs) >= APPEND_CADENCE_MS) {
    var shownTokens = tokenize(st.shownPartial)
    var nextTokens = tokenize(st.pendingPartial)
    var hasPrefixRevision = false
    for (var i = 0; i < Math.min(shownTokens.length, nextTokens.length); i++) {
      if (shownTokens[i] !== nextTokens[i]) {
        hasPrefixRevision = true
        break
      }
    }
    if (nextTokens.length > shownTokens.length) {
      st.shownPartial = shownTokens.concat(nextTokens.slice(shownTokens.length)).join(" ")
    } else {
      st.shownPartial = st.pendingPartial
    }
    st.lastAppliedMs = nowMs
    if (hasPrefixRevision && st.shownPartial !== st.pendingPartial) {
      st.pendingKind = "revise"
      st.pendingSinceMs = nowMs
    } else {
      st.pendingKind = ""
      st.pendingSinceMs = 0
    }
    return { committed: st.shownCommitted, partial: st.shownPartial }
  }
  if (st.pendingKind === "revise" && (nowMs - st.pendingSinceMs) >= REVISE_HOLD_MS) {
    st.shownPartial = st.pendingPartial
    st.pendingKind = ""
    st.pendingSinceMs = 0
    st.lastAppliedMs = nowMs
    return { committed: st.shownCommitted, partial: st.shownPartial }
  }
  return null
}

// Reconcile (committed, partial) strings into stable word items with birth/revision timestamps.
function reconcile(prevWords, committedText, partialText, nowMs) {
  var prev = Array.isArray(prevWords) ? prevWords : []
  var cTokens = tokenize(committedText)
  var pTokens = tokenize(partialText)
  var nextTokens = []
  var i
  for (i = 0; i < cTokens.length; i++) nextTokens.push({ text: cTokens[i], committed: true })
  for (i = 0; i < pTokens.length; i++) nextTokens.push({ text: pTokens[i], committed: false })

  if (nextTokens.length === 0) return []

  var out = []
  for (i = 0; i < nextTokens.length; i++) {
    var tok = nextTokens[i]
    var old = i < prev.length ? prev[i] : null
    if (old) {
      var changed = old.text !== tok.text
      out.push({
        key: old.key,
        text: tok.text,
        committed: tok.committed,
        bornAt: old.bornAt,
        revisedAt: changed ? nowMs : old.revisedAt
      })
    } else {
      out.push({
        key: i,
        text: tok.text,
        committed: tok.committed,
        bornAt: nowMs,
        revisedAt: 0
      })
    }
  }
  return out
}

// Wrap words into left-aligned lines so existing words stay rock-steady in place
// as new words append to the right (zero horizontal wiggle while reading).
function layoutLeftAligned(words, maxWidth, measureFn, lineHeight, wordGap) {
  var lh = lineHeight || 24
  var gap = wordGap != null ? wordGap : 6
  if (!Array.isArray(words) || words.length === 0 || maxWidth <= 0) {
    return { items: [], contentHeight: 0, lineCount: 0 }
  }

  var lines = []
  var curLine = []
  var curW = 0

  for (var i = 0; i < words.length; i++) {
    var w = words[i]
    var tw = Math.ceil(Number(measureFn(w.text)) || 0)
    var addW = curLine.length > 0 ? (gap + tw) : tw
    if (curLine.length > 0 && curW + addW > maxWidth) {
      lines.push(curLine)
      curLine = [{ word: w, tw: tw }]
      curW = tw
    } else {
      curLine.push({ word: w, tw: tw })
      curW += addW
    }
  }
  if (curLine.length > 0) lines.push(curLine)

  var laidOut = []
  for (var li = 0; li < lines.length; li++) {
    var line = lines[li]
    var x = 0
    var y = li * lh
    for (var wi = 0; wi < line.length; wi++) {
      var entry = line[wi]
      laidOut.push({
        key: entry.word.key,
        wordText: entry.word.text,
        committed: entry.word.committed,
        bornAt: entry.word.bornAt,
        revisedAt: entry.word.revisedAt,
        wx: x,
        wy: y,
        ww: entry.tw
      })
      x += entry.tw + gap
    }
  }

  return {
    items: laidOut,
    contentHeight: lines.length * lh,
    lineCount: lines.length
  }
}

function clamp01(x) {
  return x >= 1 ? 1 : (x > 0 ? x : 0)
}

function smoothstep(p) {
  var c = clamp01(p)
  return c * c * (3 - 2 * c)
}

// Per-word opacity: 480 ms entrance + calm 0.62..1.0 refinement glimmer over 340 ms.
function wordOpacity(word, nowMs, enterDurMs, reviseDurMs) {
  var p = enterDurMs > 0 ? smoothstep((nowMs - word.bornAt) / enterDurMs) : 1
  var r = (word.revisedAt > 0 && reviseDurMs > 0)
    ? smoothstep((nowMs - word.revisedAt) / reviseDurMs)
    : 1
  return p * (0.62 + 0.38 * r)
}
