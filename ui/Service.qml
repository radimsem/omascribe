import QtQuick
import Quickshell
import Quickshell.Io
import "../lib/Backoff.js" as Backoff
import "../lib/Protocol.js" as Protocol
import "." as Parts

Item {
  id: root

  property var shell: null
  property var manifest: null

  property var socket: null
  property bool attemptOpen: false
  property int failures: 0
  property bool connected: false

  property var latestFrame: ({
    t: "frame",
    v: 1,
    phase: "idle",
    shown: false,
    mode: "streaming",
    model: "scribe_v3_live",
    elapsed_ms: 0,
    fallback: false,
    pasted: false,
    chip: "",
    audio: { rms_db: -60.0, peak: 0.0, env: 0.0, vad: false, bands: [0.07, 0.07, 0.07, 0.07, 0.07, 0.07, 0.07, 0.07, 0.07, 0.07, 0.07, 0.07] },
    transcript: { committed: "", partial: "" },
    error: ""
  })

  signal frameReceived(var frame)

  function socketPath() {
    var rdir = Quickshell.env("XDG_RUNTIME_DIR") || ""
    return rdir + "/omascribe/hud.sock"
  }

  function connectSocket() {
    if (attemptOpen) return
    closeSocket()
    attemptOpen = true
    socket = socketComponent.createObject(root)
    socket.connected = true
  }

  function closeSocket() {
    if (!socket) return
    var old = socket
    socket = null
    old.connected = false
    old.destroy()
  }

  function makeIdleFrame() {
    return {
      t: "frame",
      v: 1,
      phase: "idle",
      shown: false,
      mode: "streaming",
      model: "scribe_v3_live",
      elapsed_ms: 0,
      fallback: false,
      pasted: false,
      chip: "",
      chip_code: "",
      fallback_model: "",
      audio: { rms_db: -60.0, peak: 0.0, env: 0.0, vad: false, bands: [0.07, 0.07, 0.07, 0.07, 0.07, 0.07, 0.07, 0.07, 0.07, 0.07, 0.07, 0.07] },
      transcript: { committed: "", partial: "" },
      error: "",
      error_code: "",
      audio_saved: false
    }
  }

  function attemptFailed() {
    if (!attemptOpen && !connected) return
    attemptOpen = false
    connected = false
    if (latestFrame && latestFrame.shown === true) {
      const idle = makeIdleFrame()
      latestFrame = idle
      frameReceived(idle)
    }
    failures = failures + 1
    reconnect.interval = Backoff.delay(failures)
    reconnect.restart()
  }

  function receiveLine(line) {
    var msg = Protocol.decode(line)
    if (!msg) return
    if (msg.t === "frame") {
      latestFrame = msg
      frameReceived(msg)
    }
  }

  Component.onCompleted: connectSocket()
  Component.onDestruction: closeSocket()

  // A Quickshell Socket never reconnects after an error, so each attempt gets a fresh instance.
  Component {
    id: socketComponent
    Socket {
      id: attempt
      path: root.socketPath()
      parser: SplitParser {
        splitMarker: "\n"
        onRead: data => {
          if (attempt === root.socket) root.receiveLine(data)
        }
      }
      onConnectionStateChanged: {
        if (attempt !== root.socket) return
        if (connected) {
          root.connected = true
          root.failures = 0
          write(Protocol.encode(Protocol.hello()))
          flush()
        } else {
          root.attemptFailed()
        }
      }
      onError: error => {
        if (attempt === root.socket) root.attemptFailed()
      }
    }
  }

  Timer {
    id: reconnect
    interval: 500
    repeat: false
    onTriggered: root.connectSocket()
  }

  // Click-through top-center voice ribbon HUD, always ready in omarchy-shell.
  Parts.HudWindow {
    service: root
  }
}
