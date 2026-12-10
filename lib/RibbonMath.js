.pragma library

function clamp(x) {
  return x >= 1 ? 1 : (x > 0 ? x : 0)
}

function easeOutCubic(p) {
  var c = clamp(p)
  return 1 - Math.pow(1 - c, 3)
}

function smoothstep(p) {
  var c = clamp(p)
  return c * c * (3 - 2 * c)
}

// Group 12 log-spaced FFT bands into [low (0..3), mid (4..7), high (8..11)].
// When silent (vad=false), inject the gentle living breathing baseline (~0.07).
function groupBands(bands, listening, vad, nowMs) {
  if (!listening) return [0, 0, 0]
  var src = []
  var i
  if (!vad) {
    for (i = 0; i < 12; i++) {
      src.push(clamp(0.07 + 0.045 * Math.sin(nowMs * 0.0021 + i * 0.5)))
    }
  } else {
    var arr = Array.isArray(bands) ? bands : []
    for (i = 0; i < 12; i++) {
      var v = Number(arr[i])
      src.push(isFinite(v) ? clamp(v) : 0.07)
    }
  }
  var avg = function (a, z) {
    var s = 0
    for (var j = a; j < z; j++) s += src[j]
    return s / (z - a)
  }
  return [avg(0, 4), avg(4, 8), avg(8, 12)]
}

// Fast attack (25 ms), smooth decay (120 ms).
function smoothGroups(prev, target, dtMs) {
  var dt = Math.max(1, Math.min(64, Number(dtMs) || 16))
  var out = []
  for (var i = 0; i < target.length; i++) {
    var p = (prev && prev[i] != null) ? prev[i] : target[i]
    var tau = target[i] > p ? 25 : 120
    out.push(p + (target[i] - p) * (1 - Math.exp(-dt / tau)))
  }
  return out
}

// Lens wave offset mirrored around the centre line (approved Direction B formula).
function waveOffset(u, level, height, cycles, speed, nowMs) {
  var env = Math.pow(Math.sin(Math.PI * u), 1.5)
  var amp = Math.min(1, 1.5 * level) * height * 0.46 + 0.6
  return env * amp * Math.sin(2 * Math.PI * cycles * u + nowMs * speed)
}

function layersFor(smoothed) {
  return [
    { a: smoothed[0] || 0, k: 1.3, sp: 0.0016, al: 0.30, role: "accent" },
    { a: smoothed[1] || 0, k: 2.4, sp: -0.0023, al: 0.50, role: "accent" },
    { a: (smoothed[2] || 0) * 1.6, k: 4.1, sp: 0.0031, al: 0.75, role: "live" }
  ]
}
