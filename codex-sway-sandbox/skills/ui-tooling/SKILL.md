---
name: ui-tooling
description: Inspect, visually classify, automate, measure, test, and performance-profile graphical desktop applications in the sway sandbox using the semantic `ui` CLI, one-frame `ui-vision` OmniParser perception, AT-SPI, cursor-free screenshots, replayable flows, and raw Wayland input tools. Use for any task that changes or verifies application UI, custom/canvas/Wine controls, layout pixel spacing, focus, pointer or keyboard interactions, staged rendering latency, accessibility state, layer-shell surfaces, or visual regressions.
---

# UI Tooling

Use the real sway display. Do not infer that a UI works from source, imports, or
type checks. Start with `ui inspect`, act through semantic selectors, verify live
state, and commit a passing `ui run` flow for every UI interaction sequence.

## Core workflow

1. Run `swaymsg -t get_outputs` and `ui inspect` to establish the live display,
   windows, exact selectors, geometry, state, values, and text.
2. Use `ui` semantic actions when accessibility is healthy. Run
   `ui-vision inspect` for custom rendering, canvases, Wine, broken/incomplete
   AT-SPI, or an independent visual cross-check. Use raw input only when neither
   represents the target.
3. Use `ui wait` conditions rather than `sleep`.
4. Run `ui measure` for exact allocated pixel geometry. Add `--expect` assertions
   when spacing or dimensions are requirements.
5. Turn `ui profiler` on only around the interaction being diagnosed. Stop it as
   soon as the UI settles.
6. Verify with `ui inspect`, `ui measure`, profiler artifacts, and `grim`.
7. Record or hand-write a JSON flow, replay it with `ui run`, and include its
   PASS transcript and screenshot/profile evidence in the PR.

## Inspect and select

```bash
ui inspect
ui inspect --app demo
ui inspect --json
ui inspect --all
ui find 'button:Submit'
```

Selectors use the printed `role:Name` form, for example `text:Name`,
`check box:Subscribe`, `page tab:Settings`, and `panel:Toolbar`. Matching is
case-insensitive. Exact names beat substrings. Add `@N` when a selector is
ambiguous, such as `text:@2`.

`inspect` merges AT-SPI allocations with sway window coordinates. Its positions,
centers, sizes, states, text, slider ranges, and values are live data.

## Classify one screenshot

`ui-vision` runs the local OmniParser detector, OCR, and icon captioner on one
fresh cursor-free frame. It is request-driven, not a live video loop:

```bash
ui-vision inspect
ui-vision inspect --app demo
ui-vision inspect --app demo --annotate /tmp/vision.png --show
ui-vision inspect --app demo --expect-text 'Saved'
ui-vision inspect --app demo --expect-elements 50 --expect-interactive 50
ui-vision inspect --json
ui-vision click @7
ui-vision click Submit
```

Compact output is `@ID* kind confidence x,y,wxh "label"`; `*` means
interactable and `-` means text. Use the short output by default to minimize
tokens, and request JSON only when source/confidence metadata is needed. IDs
belong to the cached frame. `click` verifies that the cursor-free pixels and
window geometry are unchanged, so re-run `inspect` whenever it reports a stale
scene. Florence descriptions are best-effort; prefer OCR labels and verify the
result after acting.

Choose `ui` for exact roles, state, focus, slider values, and AT-SPI actions.
Choose `ui-vision` when pixels are the source of truth. Do not send the full
scene through a language model merely to resolve a known label; run
`ui-vision click Submit` to resolve it locally.

## Act

```bash
ui click 'button:Submit'
ui click 'button:Submit' --double
ui click 640 400
ui click 'text:Name' --origin 10 20
ui move 'button:Reset'
ui type 'Sir Lancelot' --clear --tab
ui type 'saved' --enter
ui key ctrl+a Delete
ui slider 'slider:Volume' 75
ui drag 'drawing area:Canvas+52,52' --to 'drawing area:Canvas+345,235'
ui invoke 'menu item:Quit'
ui snapshot /tmp/result.png
```

Use raw coordinates only as a last resort. Widget-relative drag points remain
valid when a window moves. `invoke` fires an AT-SPI action and is preferred for
menus or popups without reliable Wayland coordinates. When a layer-shell
surface's layout supplies its frame origin, pass it to `click --origin X Y`;
`ui` then combines it with the widget-relative AT-SPI geometry. Typing targets
keyboard focus, so click the entry first.

## Wait and verify

```bash
ui wait --window demo
ui wait --gone-window splash
ui wait --selector 'button:OK'
ui wait --gone 'dialog:'
ui wait --label 'Saved:'
ui wait --focused 'text:Name'
ui wait --settle 300
```

All waits accept `--timeout`. `--settle 300` means the accessible layout has not
changed for 300 ms; it does not replace profiler evidence for paint timing.

## Measure pixels

Measure one widget for its absolute bounds or two widgets for relative edges:

```bash
ui measure 'panel:Left'
ui measure 'panel:Left' 'panel:Right'
ui measure 'panel:Left' 'panel:Right' \
  --expect gap_x=5 --expect first.width=100 --expect top_delta=0
ui measure 'panel:Left' 'panel:Right' --json
```

Coordinates are compositor pixels. `right` and `bottom` are exclusive. For two
widgets, `left_delta`, `top_delta`, `right_delta`, and `bottom_delta` describe
the second widget relative to the first. `gap_x` and `gap_y` are positive for
empty space, zero when edges touch, and negative for overlap. Assertions exit
nonzero and report expected versus measured values.

AT-SPI geometry measures allocated widget rectangles. When the requirement is
about a painted border, shadow, or canvas content rather than allocation, take a
`grim` screenshot and inspect the pixels as the visual source of truth.

## Profile UI timing

The profiler is deliberately opt-in. It catalogs AT-SPI object/window/document
events but does not subscribe to mouse motion. In parallel it polls cursor-free
Wayland frames and saves a PNG only when frame pixels change.

```bash
rm -rf /tmp/save-profile
ui profiler on /tmp/save-profile --app myapp --interval-ms 10
ui profiler mark 'before Save click'
ui click 'button:Save'
ui wait --label 'Saved'
ui wait --settle 150
ui profiler off --expect-visual 2 --expect-a11y 1
ui profiler report /tmp/save-profile
```

Use `ui profiler status` to detect a forgotten recorder. `--app` crops capture to
one application, excluding clocks and unrelated windows while reducing cost.
Choose the smallest practical interval for a short diagnostic window. Stop the
profiler immediately afterward; do not collect continuously.

The output directory contains:

- `events.jsonl`: wall-clock UTC and cross-process monotonic timestamps in
  nanoseconds, event details, source roles/names, capture duration, and screenshot
  links.
- `frame-*.png`: baseline and changed cursor-free frames.
- `metadata.json`: target, interval, clocks, and stated sampling resolution.
- `worker.log`: detached worker diagnostics.

Semantic `ui` pointer and keyboard actions add `input-dispatch` and
`input-return` markers automatically, so measure response from dispatch rather
than from the beginning of selector resolution or pointer positioning.

Treat the configured interval as a target, not guaranteed precision. A visual
change is known to have occurred by `capture_ended_monotonic_ns`; its uncertainty
includes the sample interval and `capture_duration_ms`. AT-SPI callbacks carry
their listener receipt timestamp and are usually much more precise. Use markers
or application-side `time.monotonic_ns()` logs to correlate separate processes.

## Record and replay

```bash
ui record start /tmp/flow.json
ui click 'text:Name'
ui type 'Arthur' --clear
ui click 'button:Save'
ui wait --label 'Saved'
ui record stop
ui run /tmp/flow.json --transcript /tmp/flow.txt
```

Hand-edit flows to add robust waits, measurement assertions, and bounded
profiling:

```json
{
  "steps": [
    {"do": "measure", "first": "panel:A", "second": "panel:B",
     "expect": {"gap_x": 5}},
    {"do": "profiler", "op": "on", "directory": "/tmp/profile",
     "app": "demo", "interval_ms": 10},
    {"do": "click", "target": "button:Run"},
    {"do": "wait", "label": "Complete"},
    {"do": "profiler", "op": "off", "expect_visual": 2,
     "expect_a11y": 2}
  ]
}
```

Supported flow actions are `exec`, `click`, `vision-click`, `vision-wait`,
`move`, `drag`, `slider`, `invoke`, `type`, `key`, `wait`, `snapshot`, `measure`,
`profiler`, and `sleep`. A `vision-click` step refreshes the one-frame scene
before clicking; `vision-wait` asserts text from a later visual frame. Set
`min_elements` or `min_interactive` when the test must also prove scene density:

```json
{"do":"vision-click", "target":"Submit", "app":"demo",
 "annotation":"/tmp/vision.png"}
{"do":"vision-wait", "label":"STATUS SAVED", "app":"demo",
 "annotation":"/tmp/vision-saved.png", "min_interactive":50}
```

Prefer condition waits. A failed replay writes a failure screenshot beside the
flow.

## Raw display and input tools

```bash
swaymsg -t get_outputs
swaymsg -t get_tree
swaymsg -t get_bar_config
grim /tmp/screen.png
wlpointer move-click 402 450
wlpointer drag 402 450 700 500
wlpointer scroll 0 3
wlkeyboard ctrl+a --text 'replacement'
wtype 'unicode text'
```

`wlpointer` uses wlroots virtual pointer input, and `wlkeyboard` maintains a full
XKB virtual keyboard across a sequence. Use `wtype` for Unicode plain text.
Layer-shell surfaces do not appear in sway's regular tree. For them, derive click
targets from layout constants or a screenshot and use `wlpointer`; use semantic
`ui` selectors whenever AT-SPI exposes the surface.

See `examples/ui-demo/tooling-flow.json` for pixel and profiler assertions and
`examples/ui-demo/test-profiler-timing.py` for cross-process timing validation.
See `examples/ui-demo/vision-canvas-flow.json` for a PNG-only Tk/XWayland app
whose controls are invisible to AT-SPI.
See `examples/ui-demo/vision-pages-flow.json` for a three-page PNG-only route
that asserts 50 or more detected controls per page before navigating onward.
