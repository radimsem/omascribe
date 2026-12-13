pragma Singleton

import QtQuick
import Quickshell.Io
import qs.Commons as Commons

// Watches Omarchy's active theme colors.toml for semantic hues not exposed on Color
// (specifically theme green for the Done state and yellow/orange for Fallback/Live).
QtObject {
  id: root
  property var colors: ({})
  readonly property color green: colors.green || Commons.Color.accent
  readonly property color yellow: colors.yellow || Commons.Color.warning
  readonly property color orange: colors.orange || Commons.Color.bar.active

  property Connections themeChanges: Connections {
    target: Commons.Color
    function onShellValuesChanged() { root.colorsFile.reload() }
  }

  property FileView colorsFile: FileView {
    path: Commons.Color.currentThemePath + "/colors.toml"
    watchChanges: true
    printErrors: false
    onFileChanged: reload()
    onLoadFailed: root.colors = {}
    onLoaded: {
      const values = {}
      const lines = text().split("\n")
      for (let i = 0; i < lines.length; i++) {
        const match = lines[i].match(/^\s*(green|yellow|orange)\s*=\s*["']?(#[0-9a-fA-F]{6})/)
        if (match) values[match[1]] = match[2]
      }
      root.colors = values
    }
  }
}
