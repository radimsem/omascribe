# omascribe Design Specification (Direction B — Voice Ribbon)

Implements the approved design from `omarchy-elevenlabs-dictation-hud-approved-design.md` (`HudRibbon.dc.html` + `sim.js`).

## Placement & Surface
* Layer-shell overlay (`WlrLayer.Overlay`, namespace `omarchy-dictation-hud`, `WlrKeyboardFocus.None`, empty click-through `mask: Region {}`).
* Anchored **top-center**, `10 px` below `Style.bar.sizeHorizontal` on `focusedScreen()`.
* Ribbon row stays fixed at the top of the capsule; captions grow downward beneath it so the ribbon never shifts while speaking.
* Surface: `Util.alpha(Color.background, 0.95)`, `1 px` `Color.popups.border`.

## Geometry
* Capsule (no captions): `320 px` wide, `46 px` row + `1 px` border, `radius: 24`.
* Capsule (with captions): `560 px` wide, `radius: Style.cornerRadius + 8`.
* Error capsule: `440 px` wide.
* Ribbon row: `46 px` tall, `padding: 0 18`, `gap: 12`; `8 px` status dot, `34 px` wave canvas, `11 px` chip (`padding: 1 8`, `radius: 10`).
* Captions: `15 px` `Style.font.family`, `24 px` line height, centered, max 2 lines (`62 px` viewport, non-scrollable), top `6 px` fade mask.

## Motion
* All durations routed through `Style.duration(ms)`; easing `Easing.OutCubic` unless noted.
* Entrance `180 ms` (`opacity 0→1`, `scale 0.96→1`); exit `120 ms` (reverse, window unmaps after exit completes).
* Capsule width, radius, caption height: `180 ms`; border color: `150 ms` linear.
* Word entrance: `480 ms` smoothstep opacity (`0→1`), zero vertical movement.
* Partial → committed: `220 ms` linear color transition (`popups.text` 68% → 100%).
* Partial word revised: `320 ms` smoothstep opacity dip to `45%` and back.
* Overflow past line 2: inner block eases upward (`tau = 220 ms`); leaving top line fades to `0` (`tau = 160 ms`).
* Band smoothing: `25 ms` attack, `120 ms` decay; 3 harmonic lens layers (`k = 1.3 / 2.4 / 4.1`) + `1.5 px` mid centre line.
