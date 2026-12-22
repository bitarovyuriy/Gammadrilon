---
name: gammadrilon-ui-check
description: Inspect and verify Gammadrilon's PyQt interface in isolated profiles, including layout, theme states, and packaged visual resources.
---

# Gammadrilon interface checks

Use for this repository's visual UI changes. Preserve the chosen monochrome «Пульт» design and existing functionality unless the user changes that direction. `PLAN.md` records current decisions.

## Isolated visual review

- `tests/modes_check.py` demonstrates a real `MainWindow` with a temporary profile and virtual gamma, refresh rate, monitor, CPU and GPU actions. Its setup also suppresses startup helpers and hotkeys. Inspect it before reuse: it runs a scenario as a script, so importing it normally is not just fixture setup.
- Before creating a window, isolate `LOCALAPPDATA`, `APPDATA` and `ProgramData`; additionally replace DNS, zapret, update checks and other system-facing operations relevant to the selected pages. The existing `tools/visual_check.py` does not itself isolate the profile. Do not start, stop, update or reconfigure a working bypass service merely to take screenshots.
- Use Qt offscreen with `QT_QPA_FONTDIR=C:/Windows/Fonts` on Windows so text is rendered. Compare the same pages and scroll positions before and after changes, including dark and light themes, the minimum 720×560 logical window, and the bottom of long pages. Inspect button hover, pressed, checked, focus and disabled states; check keyboard access and horizontal clipping. For a relevant scaling check, set `QT_SCALE_FACTOR=1.5` and Qt high-DPI attributes before creating `QApplication`.
- For English, start with an isolated profile whose language is already set to English; some nested pages are translated on restart. Report simulated values as simulated and distinguish screenshots from a real Windows interaction test.
- Check both the default dashboard and a copy of the saved `%ProgramData%/Gammadrilon/dashboard.json` when relevant. Exercise S/M/L rows and both wide and narrow layouts; check each control against every parent rectangle, since a full-size button can still be clipped by its selector. Keep the original layout file untouched.

## Packaged controls

`gd_theme.py` resolves QSS SVG controls under `assets/controls` relative to its own file. Both PyInstaller specs must include those files and the Qt SVG support. After changing them, verify the onedir resources and onefile archive, including a resource root with spaces and non-ASCII characters, and render the packaged stylesheet in Qt. Comparing the packed stylesheet and control-state images with the source version detects missing resources without launching the normal app against a live profile.
