import QtQuick
import Quickshell
import Quickshell.Hyprland
import Quickshell.Wayland
import qs.Commons
import qs.Commons as Commons
import "../lib/RibbonMath.js" as RibbonMath
import "../lib/WordStream.js" as WordStream
import "." as Parts

// Approved Direction B voice ribbon HUD anchored top-center, 10 px below the bar.
// Purely visual click-through surface (never takes keyboard focus or pointer events).
Item {
  id: root

  property var service: null

  property bool shown: false
  // Kept mapped through the 120 ms exit animation so close never cuts off.
  property bool mapped: false

  property string phase: "idle"
  property string mode: "streaming"
  property string chip: ""
  property string chipCode: ""
  property string fallbackModel: ""
  property string errorText: ""
  property string errorCode: ""
  property bool audioSaved: false
  property bool fallback: false
  property bool pasted: false
  property bool vad: false
  property real env: 0
  property var rawBands: [0.07, 0.07, 0.07, 0.07, 0.07, 0.07, 0.07, 0.07, 0.07, 0.07, 0.07, 0.07]

  Commons.Translations {
    id: strings
    directory: Qt.resolvedUrl("i18n")
  }

  readonly property string displayChip: {
    if (chipCode === "finalizing") return strings.t("chip.finalizing")
    if (chipCode === "pasted") return strings.t("chip.pasted")
    if (chipCode === "cancelled") return strings.t("chip.cancelled")
    if (chipCode === "paused") return strings.t("chip.paused")
    if (chipCode === "fallback") return strings.t("chip.fallback").arg(fallbackModel !== "" ? fallbackModel : "Hex")
    return chip
  }

  readonly property string displayError: {
    if (errorCode !== "") {
      const key = "error." + errorCode
      let base = strings.t(key)
      if (base === key) base = strings.t("error.network")
      return audioSaved ? strings.t("error.saved_suffix").arg(base) : base
    }
    if (errorText !== "") return errorText
    return strings.t("error.network")
  }

  // Smoothed 3-group levels [low, mid, high]
  property var smoothedGroups: [0, 0, 0]

  // Animation clocks (driven only while mapped === true; 0 CPU when idle)
  property real nowMs: Date.now()
  property real lastTickMs: Date.now()
  property real phaseStartedMs: Date.now()
  property real scrollOffsetY: 0
  property real captionContentHeight: 0
  property var leavingFade: ({})

  // Stabilized word state (debounces noisy partial refinements so reading stays calm)
  property var wordState: []
  property var stabilizer: WordStream.createStabilizer()
  property string lastTranscriptSig: ""

  readonly property bool isErr: phase === "error"
  readonly property bool isDone: phase === "done"
  readonly property bool isListening: phase === "listening"
  readonly property bool isPaused: phase === "paused"
  readonly property bool isCancelled: phase === "cancelled"
  readonly property bool isTranscribing: phase === "transcribing"
  readonly property bool hasCaptions: !isErr && !isCancelled && wordModel.count > 0 && mode !== "batch"

  readonly property color softText: Util.alpha(Commons.Color.popups.text, 0.68)
  readonly property color doneGreen: Parts.Palette.green
  readonly property color warnColor: Parts.Palette.yellow
  readonly property color liveColor: Commons.Color.bar.active

  readonly property real capsuleWidth: isErr ? 440 : (hasCaptions ? 560 : 320)
  readonly property real capsuleRadius: hasCaptions ? (Style.cornerRadius + 8) : 24
  readonly property real captionTargetHeight: hasCaptions ? Math.min(captionContentHeight + 14, 62) : 0

  readonly property real doneRingProgress: {
    if (!isDone) return 1
    var d = Style.duration(450)
    if (d <= 0) return 1
    return RibbonMath.easeOutCubic((nowMs - phaseStartedMs) / d)
  }

  ListModel {
    id: wordModel
  }

  FontMetrics {
    id: captionMetrics
    font.family: Style.font.family
    font.pixelSize: 15
  }

  function focusedScreen() {
    const mon = Hyprland.focusedMonitor
    if (mon && mon.name) {
      for (let i = 0; i < Quickshell.screens.length; i++) {
        if (Quickshell.screens[i].name === mon.name) return Quickshell.screens[i]
      }
    }
    return Quickshell.screens.length > 0 ? Quickshell.screens[0] : null
  }

  function resetSession() {
    wordState = []
    stabilizer = WordStream.createStabilizer()
    lastTranscriptSig = ""
    wordModel.clear()
    captionContentHeight = 0
    leavingFade = ({})
    scrollOffsetY = 0
    smoothedGroups = [0, 0, 0]
  }

  function applyRenderedWords(committedText, partialText, ts) {
    const sig = committedText + "\u0000" + partialText
    if (sig === lastTranscriptSig) return
    lastTranscriptSig = sig

    wordState = WordStream.reconcile(wordState, committedText, partialText, ts)
    const maxW = 560 - 48
    const gap = Math.max(5, Math.round(captionMetrics.averageCharacterWidth * 0.6))
    const layout = WordStream.layoutLeftAligned(
      wordState,
      maxW,
      function (t) { return captionMetrics.advanceWidth(t) },
      24,
      gap
    )
    captionContentHeight = layout.contentHeight

    const items = layout.items
    // Update ListModel in place so delegates survive & ColorAnimation / x-glide run smoothly.
    while (wordModel.count > items.length) {
      wordModel.remove(wordModel.count - 1)
    }
    for (let i = 0; i < items.length; i++) {
      const it = items[i]
      if (i < wordModel.count) {
        wordModel.set(i, it)
      } else {
        wordModel.append(it)
      }
    }
  }

  function syncWords(committedText, partialText, ts, forceFlush) {
    const res = WordStream.stabilize(stabilizer, committedText, partialText, ts, forceFlush)
    stabilizer = res.state
    if (res.changed) {
      applyRenderedWords(res.committed, res.partial, ts)
    }
  }

  function applyFrame(f) {
    if (!f) return
    var ts = Date.now()
    nowMs = ts

    const nextShown = f.shown === true && f.phase !== "idle"
    const nextPhase = String(f.phase || "idle")
    if (nextPhase !== phase) {
      const prevPhase = phase
      phase = nextPhase
      phaseStartedMs = ts
      // Only clear words when starting a brand-new dictation, not when resuming from pause.
      if (nextPhase === "listening" && prevPhase !== "paused") {
        resetSession()
      } else if (nextPhase === "cancelled") {
        resetSession()
      }
    }

    mode = String(f.mode || "streaming")
    chip = String(f.chip || "")
    chipCode = String(f.chip_code || "")
    fallbackModel = String(f.fallback_model || "")
    errorText = String(f.error || "")
    errorCode = String(f.error_code || "")
    audioSaved = f.audio_saved === true
    fallback = f.fallback === true
    pasted = f.pasted === true

    var audio = f.audio || {}
    vad = audio.vad === true
    env = Number(audio.env) || 0
    if (Array.isArray(audio.bands) && audio.bands.length === 12) {
      rawBands = audio.bands
    }

    const tr = f.transcript || {}
    if (nextPhase !== "idle" && nextPhase !== "cancelled") {
      const flush = nextPhase === "transcribing" || nextPhase === "done" || nextPhase === "paused"
      syncWords(String(tr.committed || ""), String(tr.partial || ""), ts, flush)
    }

    if (nextShown) {
      unmapTimer.stop()
      if (!mapped) {
        panel.screen = focusedScreen()
        mapped = true
        lastTickMs = ts
      }
      shown = true
    } else if (shown) {
      shown = false
      const exitDur = Style.duration(120)
      if (exitDur <= 0) {
        mapped = false
        resetSession()
      } else {
        unmapTimer.interval = exitDur + 20
        unmapTimer.restart()
      }
    }
  }

  Connections {
    target: root.service
    function onFrameReceived(frame) { root.applyFrame(frame) }
  }

  Timer {
    id: unmapTimer
    interval: 140
    repeat: false
    onTriggered: {
      if (!root.shown) {
        root.mapped = false
        root.resetSession()
      }
    }
  }

  // 60 fps visual driver — runs ONLY while HUD is visible/mapped.
  Timer {
    id: frameClock
    interval: 16
    repeat: true
    running: root.mapped
    onTriggered: {
      var ts = Date.now()
      var dt = Math.max(1, Math.min(64, ts - root.lastTickMs))
      root.lastTickMs = ts
      root.nowMs = ts

      // Release staged partial updates once their calm stability window elapses
      const settled = WordStream.tickStabilizer(root.stabilizer, ts)
      if (settled) {
        root.applyRenderedWords(settled.committed, settled.partial, ts)
      }

      // Smooth 12 bands -> [low, mid, high] with 25 ms attack / 120 ms decay
      var target = RibbonMath.groupBands(root.rawBands, root.isListening, root.vad, ts)
      root.smoothedGroups = RibbonMath.smoothGroups(root.smoothedGroups, target, dt)

      // Exponential scroll follow (tau = 220 ms) when captions exceed 2 lines
      var viewH = captionViewport.height
      var contentH = root.captionContentHeight + 14
      var targetY = Math.min(0, viewH - contentH)
      var scrollTau = Style.duration(220)
      if (scrollTau <= 0) {
        root.scrollOffsetY = targetY
      } else {
        root.scrollOffsetY = root.scrollOffsetY + (targetY - root.scrollOffsetY) * (1 - Math.exp(-dt / scrollTau))
      }

      // Leaving top-line word fade (tau = 160 ms)
      var cut = Math.max(0, contentH - viewH)
      var fadeTau = Style.duration(160)
      var kFade = fadeTau > 0 ? (1 - Math.exp(-dt / fadeTau)) : 1
      const nextFade = ({})
      for (let i = 0; i < wordModel.count; i++) {
        const row = wordModel.get(i)
        const key = String(row.key)
        const gone = (cut > 1 && (row.wy + 12) < cut) ? 0 : 1
        const prevVal = root.leavingFade[key]
        nextFade[key] = prevVal === undefined ? gone : prevVal + (gone - prevVal) * kFade
      }
      root.leavingFade = nextFade

      if (waveCanvas.visible) waveCanvas.requestPaint()
    }
  }

  PanelWindow {
    id: panel
    visible: root.mapped
    anchors { top: true; left: true; right: true }
    implicitHeight: Style.bar.sizeHorizontal + 10 + 140
    color: "transparent"
    WlrLayershell.namespace: "omarchy-dictation-hud"
    WlrLayershell.layer: WlrLayer.Overlay
    WlrLayershell.keyboardFocus: WlrKeyboardFocus.None
    exclusionMode: ExclusionMode.Ignore
    // Click-through: never blocks pointer events to windows beneath.
    mask: Region {}

    // Outer container carrying the entrance/exit opacity & 0.96 -> 1 scale.
    Item {
      id: presenter
      width: capsule.width + 12
      height: capsule.height + 12
      anchors.horizontalCenter: parent.horizontalCenter
      anchors.top: parent.top
      anchors.topMargin: Style.bar.sizeHorizontal + 10 - 6

      opacity: root.shown ? 1 : 0
      scale: root.shown ? 1 : 0.96

      Behavior on opacity {
        NumberAnimation {
          duration: Style.duration(root.shown ? 180 : 120)
          easing.type: Easing.OutCubic
        }
      }
      Behavior on scale {
        NumberAnimation {
          duration: Style.duration(root.shown ? 180 : 120)
          easing.type: Easing.OutCubic
        }
      }

      // Done confirmation ring: 4 px green ring shrinking to 0 over 450 ms.
      Rectangle {
        visible: root.isDone && root.doneRingProgress < 1
        readonly property real ringSpread: 4 * (1 - root.doneRingProgress)
        anchors.centerIn: capsule
        width: capsule.width + ringSpread * 2
        height: capsule.height + ringSpread * 2
        radius: capsule.radius + ringSpread
        color: "transparent"
        border.width: Math.max(0, ringSpread)
        border.color: root.doneGreen
      }

      Rectangle {
        id: capsule
        anchors.centerIn: parent
        width: root.capsuleWidth
        height: ribbonRow.height + captionViewport.height + 2
        radius: root.capsuleRadius
        clip: true
        color: Util.alpha(Commons.Color.background, 0.95)
        border.width: 1
        border.color: root.isErr
          ? Commons.Color.urgent
          : (root.isDone ? root.doneGreen : Commons.Color.popups.border)

        Behavior on width {
          NumberAnimation { duration: Style.duration(180); easing.type: Easing.OutCubic }
        }
        Behavior on radius {
          NumberAnimation { duration: Style.duration(180); easing.type: Easing.OutCubic }
        }
        Behavior on border.color {
          ColorAnimation { duration: Style.duration(150); easing.type: Easing.Linear }
        }

        // Fixed ribbon row at top — never shifts when captions grow downward.
        Item {
          id: ribbonRow
          anchors.top: parent.top
          anchors.topMargin: 1
          anchors.left: parent.left
          anchors.right: parent.right
          height: 46

          Row {
            anchors.fill: parent
            anchors.leftMargin: 18
            anchors.rightMargin: 18
            spacing: 12

            // Status dot (8 px circle)
            Item {
              width: 8
              height: parent.height

              Rectangle {
                width: 8
                height: 8
                radius: 4
                anchors.centerIn: parent
                color: root.isErr
                  ? Commons.Color.urgent
                  : (root.isDone
                      ? root.doneGreen
                      : (root.isCancelled
                          ? root.softText
                          : (root.isListening ? root.liveColor : Commons.Color.accent)))
                opacity: (root.isListening && !root.vad)
                  ? (0.6 + 0.4 * Math.sin(root.nowMs * 0.004))
                  : 1
                scale: 1 + 0.35 * (root.isListening ? root.env : 0)
              }
            }

            // Three-harmonic voice ribbon Canvas (fills remaining width, 34 px tall)
            Canvas {
              id: waveCanvas
              visible: !root.isErr
              width: Math.max(40, parent.width - 8 - 12 - (chipBox.visible ? chipBox.width + 12 : 0))
              height: 34
              anchors.verticalCenter: parent.verticalCenter

              onPaint: {
                var ctx = getContext("2d")
                var w = width
                var h = height
                if (w <= 0 || h <= 0) return
                ctx.clearRect(0, 0, w, h)

                var mid = h / 2
                var layers = RibbonMath.layersFor(root.smoothedGroups)
                var accentStr = Commons.Color.accent.toString()
                var liveStr = root.liveColor.toString()
                var textStr = (root.isDone ? root.doneGreen : Commons.Color.popups.text).toString()

                for (let li = 0; li < layers.length; li++) {
                  const L = layers[li]
                  ctx.beginPath()
                  for (let x = 0; x <= w; x += 3) {
                    ctx.lineTo(x, mid + RibbonMath.waveOffset(x / w, L.a, h, L.k, L.sp, root.nowMs))
                  }
                  for (let xr = w; xr >= 0; xr -= 3) {
                    ctx.lineTo(xr, mid - RibbonMath.waveOffset(xr / w, L.a, h, L.k, L.sp, root.nowMs))
                  }
                  ctx.closePath()
                  ctx.globalAlpha = L.al
                  ctx.fillStyle = L.role === "live" ? liveStr : accentStr
                  ctx.fill()
                }

                // 1.5 px centre line following the mid layer
                const midLayer = layers[1]
                ctx.globalAlpha = 0.9
                ctx.lineWidth = 1.5
                ctx.strokeStyle = textStr
                ctx.beginPath()
                for (let xm = 0; xm <= w; xm += 3) {
                  const y = mid + RibbonMath.waveOffset(xm / w, midLayer.a, h, midLayer.k, midLayer.sp, root.nowMs)
                  if (xm === 0) ctx.moveTo(xm, y)
                  else ctx.lineTo(xm, y)
                }
                ctx.stroke()

                // Finalizing travelling light (120 px accent beam crossing every 900 ms)
                if (root.isTranscribing) {
                  const pt = root.nowMs - root.phaseStartedMs
                  const pos = ((pt % 900) / 900) * (w + 120) - 60
                  const x0 = Math.max(0, pos - 60)
                  const x1 = Math.min(w, pos + 60)
                  if (x1 > x0) {
                    const gr = ctx.createLinearGradient(pos - 60, 0, pos + 60, 0)
                    gr.addColorStop(0, "rgba(0,0,0,0)")
                    gr.addColorStop(0.5, accentStr)
                    gr.addColorStop(1, "rgba(0,0,0,0)")
                    ctx.globalAlpha = 1
                    ctx.lineWidth = 3
                    ctx.lineCap = "round"
                    ctx.strokeStyle = gr
                    ctx.beginPath()
                    ctx.moveTo(x0, mid)
                    ctx.lineTo(x1, mid)
                    ctx.stroke()
                  }
                }
                ctx.globalAlpha = 1
              }
            }

            // Error message (replaces wave + chip in error state)
            Text {
              visible: root.isErr
              anchors.verticalCenter: parent.verticalCenter
              textFormat: Text.PlainText
              text: root.displayError
              font.family: Style.font.family
              font.pixelSize: 12
              color: Commons.Color.urgent
              elide: Text.ElideRight
              width: Math.max(0, parent.width - 20)
            }

            // Right-hand status/context chip
            Rectangle {
              id: chipBox
              visible: !root.isErr && root.displayChip !== ""
              anchors.verticalCenter: parent.verticalCenter
              height: chipLabel.implicitHeight + 4
              width: chipLabel.implicitWidth + 16
              radius: 10
              color: "transparent"
              border.width: 1
              border.color: root.fallback
                ? root.warnColor
                : (root.isPaused ? Util.alpha(Commons.Color.accent, 0.55) : "transparent")

              Text {
                id: chipLabel
                anchors.centerIn: parent
                textFormat: Text.PlainText
                text: root.displayChip
                font.family: Style.font.family
                font.pixelSize: 11
                lineHeight: 16
                lineHeightMode: Text.FixedHeight
                color: root.fallback
                  ? root.warnColor
                  : (root.isDone
                      ? root.doneGreen
                      : (root.isPaused ? Commons.Color.accent : root.softText))
              }
            }
          }
        }

        // Caption viewport growing downward beneath the ribbon (max 2 lines = 62 px)
        Item {
          id: captionViewport
          anchors.top: ribbonRow.bottom
          anchors.left: parent.left
          anchors.right: parent.right
          height: root.captionTargetHeight
          clip: true

          Behavior on height {
            NumberAnimation { duration: Style.duration(180); easing.type: Easing.OutCubic }
          }

          Item {
            id: captionInner
            x: 24
            y: 2 + root.scrollOffsetY
            width: Math.max(0, parent.width - 48)
            height: root.captionContentHeight

            Repeater {
              model: wordModel

              delegate: Text {
                id: wordDelegate
                required property int key
                required property string wordText
                required property bool committed
                required property real bornAt
                required property real revisedAt
                required property real wx
                required property real wy

                property bool placed: false
                Component.onCompleted: placed = true

                x: wx
                y: wy
                height: 24
                text: wordText
                textFormat: Text.PlainText
                font.family: Style.font.family
                font.pixelSize: 15
                lineHeight: 24
                lineHeightMode: Text.FixedHeight
                color: committed ? Commons.Color.popups.text : root.softText
                opacity: {
                  const base = WordStream.wordOpacity(
                    { bornAt: bornAt, revisedAt: revisedAt },
                    root.nowMs,
                    Style.duration(480),
                    Style.duration(340)
                  )
                  const g = root.leavingFade[String(key)]
                  return base * (g === undefined ? 1 : g)
                }

                // Already-placed words glide gently when a centered line adjusts; new words appear in place.
                Behavior on x {
                  enabled: wordDelegate.placed
                  NumberAnimation { duration: Style.duration(160); easing.type: Easing.OutCubic }
                }
                Behavior on y {
                  enabled: wordDelegate.placed
                  NumberAnimation { duration: Style.duration(180); easing.type: Easing.OutCubic }
                }
                Behavior on color {
                  ColorAnimation { duration: Style.duration(220); easing.type: Easing.Linear }
                }
              }
            }
          }

          // Top 6 px soft fade edge matching HudRibbon's linear-gradient top mask
          Rectangle {
            visible: root.hasCaptions && root.scrollOffsetY < -1
            anchors.top: parent.top
            anchors.left: parent.left
            anchors.right: parent.right
            height: 8
            gradient: Gradient {
              GradientStop { position: 0.0; color: Util.alpha(Commons.Color.background, 0.95) }
              GradientStop { position: 1.0; color: "transparent" }
            }
          }
        }
      }
    }
  }
}
