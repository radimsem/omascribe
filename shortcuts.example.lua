-- Loaded automatically by Omarchy's default/hypr/dictation-backend.lua
-- whenever `omascribe` is the active dictation backend.
-- Uses non_consuming = true + runtime active marker so Escape and Alt+P
-- never interfere with Neovim, browsers, or other apps when idle.
local runtime = os.getenv("XDG_RUNTIME_DIR") or ("/run/user/" .. (os.getenv("UID") or "1000"))
local active_marker = runtime .. "/omascribe/active"

local function dictation_active()
  local f = io.open(active_marker, "r")
  if not f then
    return false
  end
  f:close()
  return true
end

o.bind("ESCAPE", "Cancel dictation", function()
  if dictation_active() then
    hl.exec_cmd("omascribe dictation cancel")
  end
end, { non_consuming = true })

o.bind("ALT + P", "Pause or resume dictation", function()
  if dictation_active() then
    hl.exec_cmd("omascribe dictation pause")
  end
end, { non_consuming = true })
