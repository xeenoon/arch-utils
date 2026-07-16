#!/usr/bin/env python3
"""ui-vision — one-frame OmniParser UI perception for the sway sandbox.

Capture one cursor-free Wayland frame, detect interactable regions with the
OmniParser V2 YOLO checkpoint, label text with local Tesseract OCR, and caption
only otherwise-unlabelled icons with the local OmniParser Florence checkpoint.
The compact numbered scene is cached so a later ``ui-vision click ID`` can act
without asking a language model to repeat coordinates.
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


DEFAULT_MODEL_DIR = os.environ.get(
    "UI_VISION_MODEL_DIR", "/opt/omniparser-v2")
DEFAULT_SCENE = os.environ.get(
    "UI_VISION_SCENE", "/tmp/ui-vision-scene.json")
DEFAULT_ANNOTATION = "/tmp/ui-vision-annotated.png"


def die(message, code=1):
    print("ui-vision: " + message, file=sys.stderr)
    raise SystemExit(code)


def run(argv, **kwargs):
    try:
        return subprocess.run(argv, check=True, **kwargs)
    except FileNotFoundError:
        die("required command is not installed: %s" % argv[0])
    except subprocess.CalledProcessError as exc:
        detail = getattr(exc, "stderr", b"")
        if isinstance(detail, bytes):
            detail = detail.decode(errors="replace")
        die("command failed: %s%s" % (
            " ".join(argv), ": " + detail.strip() if detail else ""))


def sway_windows():
    tree = json.loads(run(
        ["swaymsg", "-t", "get_tree"], capture_output=True, text=True).stdout)
    windows = []

    def walk(node):
        if node.get("app_id") or node.get("window_properties"):
            rect = node["rect"]
            window_rect = node["window_rect"]
            windows.append({
                "app_id": node.get("app_id")
                or node.get("window_properties", {}).get("class", ""),
                "title": node.get("name") or "",
                "focused": node.get("focused", False),
                "x": rect["x"] + window_rect["x"],
                "y": rect["y"] + window_rect["y"],
                "w": window_rect["width"],
                "h": window_rect["height"],
            })
        for child in node.get("nodes", []) + node.get("floating_nodes", []):
            walk(child)

    walk(tree)
    return windows


def app_geometry(app):
    if not app:
        return None
    needle = app.lower()
    matches = [window for window in sway_windows()
               if needle in window["app_id"].lower()
               or needle in window["title"].lower()]
    if not matches:
        die("no sway window matches %r" % app)
    matches.sort(key=lambda window: (not window["focused"],
                                     -(window["w"] * window["h"])))
    window = matches[0]
    return [window[key] for key in ("x", "y", "w", "h")]


def capture_frame(app=None):
    geometry = app_geometry(app)
    argv = ["grim"]
    if geometry:
        argv += ["-g", "%d,%d %dx%d" % tuple(geometry)]
    argv += ["-t", "png", "-"]
    data = run(argv, capture_output=True).stdout
    with tempfile.NamedTemporaryFile(suffix=".png") as tmp:
        tmp.write(data)
        tmp.flush()
        image = Image.open(tmp.name).convert("RGB")
        image.load()
    return image, hashlib.sha256(image.tobytes()).hexdigest(), geometry


def normalize_text(value):
    return " ".join((value or "").replace("|", " ").split())


def searchable_text(value):
    return " ".join(re.findall(r"\w+", normalize_text(value).lower()))


def box_area(box):
    return max(0, box[2] - box[0]) * max(0, box[3] - box[1])


def intersection(box1, box2):
    return max(0, min(box1[2], box2[2]) - max(box1[0], box2[0])) \
        * max(0, min(box1[3], box2[3]) - max(box1[1], box2[1]))


def overlap_ratio(box1, box2):
    common = intersection(box1, box2)
    smallest = min(box_area(box1), box_area(box2))
    return common / smallest if smallest else 0


def center(box):
    return ((box[0] + box[2]) // 2, (box[1] + box[3]) // 2)


def detect_controls(image, model_path, confidence, image_size):
    try:
        from ultralytics import YOLO
    except ImportError:
        die("OmniParser runtime is missing (install ultralytics and PyTorch)")
    if not os.path.isfile(model_path):
        die("detector checkpoint is missing: %s" % model_path)
    model = YOLO(model_path)
    result = model.predict(
        image, conf=confidence, iou=0.1, imgsz=image_size, device="cpu",
        verbose=False)[0]
    controls = []
    for detected in result.boxes:
        coords = [round(float(value)) for value in detected.xyxy[0]]
        coords[0] = max(0, min(image.width - 1, coords[0]))
        coords[1] = max(0, min(image.height - 1, coords[1]))
        coords[2] = max(coords[0] + 1, min(image.width, coords[2]))
        coords[3] = max(coords[1] + 1, min(image.height, coords[3]))
        controls.append({
            "kind": "control", "box": coords,
            "confidence": round(float(detected.conf[0]), 3),
            "interactive": True, "label": "", "source": "omniparser",
        })
    # OmniParser intentionally keeps the smaller of nested duplicate regions.
    filtered = []
    for candidate in sorted(controls, key=lambda item: box_area(item["box"])):
        if any(overlap_ratio(candidate["box"], kept["box"]) > 0.82
               for kept in filtered):
            continue
        # Thin controls such as sliders can be emitted as two adjacent pieces.
        # Keep the more confident small region instead of captioning its shadow
        # or lower edge as a second control.
        cx, cy = center(candidate["box"])
        nearby = [kept for kept in filtered
                  if box_area(candidate["box"]) < 1600
                  and box_area(kept["box"]) < 1600
                  and abs(cx - center(kept["box"])[0]) < 20
                  and abs(cy - center(kept["box"])[1]) < 32]
        if nearby:
            best = nearby[0]
            if candidate["confidence"] > best["confidence"]:
                filtered.remove(best)
                filtered.append(candidate)
            continue
        filtered.append(candidate)
    return filtered


def ocr_lines(image, minimum_confidence=25):
    try:
        import pytesseract
        from pytesseract import Output
    except ImportError:
        die("OCR runtime is missing (install pytesseract and tesseract)")
    # Desktop fonts are small; 2x high-quality resampling is much more reliable
    # while all returned coordinates remain in compositor pixels.
    scale = 2
    enlarged = image.resize(
        (image.width * scale, image.height * scale), Image.Resampling.LANCZOS)
    data = pytesseract.image_to_data(
        enlarged, output_type=Output.DICT, config="--psm 12")
    words = []
    for index, raw in enumerate(data["text"]):
        text = normalize_text(raw)
        try:
            confidence = float(data["conf"][index])
        except (TypeError, ValueError):
            continue
        if not text or confidence < minimum_confidence:
            continue
        x = round(data["left"][index] / scale)
        y = round(data["top"][index] / scale)
        w = max(1, round(data["width"][index] / scale))
        h = max(1, round(data["height"][index] / scale))
        words.append({
            "kind": "text",
            "box": [x, y, x + w, y + h],
            "confidence": round(confidence / 100, 3),
            "interactive": False,
            "label": text,
            "source": "tesseract",
        })
    return words


def box_gap(control, text):
    cbox, tbox = control["box"], text["box"]
    cx, cy = center(cbox)
    tx, ty = center(tbox)
    if intersection(cbox, tbox):
        return 0
    vertical_overlap = max(0, min(cbox[3], tbox[3]) - max(cbox[1], tbox[1]))
    if vertical_overlap <= 0 and abs(cy - ty) > max(10, (cbox[3] - cbox[1]) // 2):
        return 10_000
    horizontal = max(cbox[0] - tbox[2], tbox[0] - cbox[2], 0)
    vertical = max(cbox[1] - tbox[3], tbox[1] - cbox[3], 0)
    return horizontal + vertical * 3


def fuse_text(controls, text_lines, image_width):
    unused = set(range(len(text_lines)))
    max_gap = max(14, round(image_width * 0.012))
    for control in controls:
        matches = []
        for index in list(unused):
            text = text_lines[index]
            score = box_gap(control, text)
            if score <= max_gap:
                matches.append((score, text["box"][0], index))
        # Prefer contained text, then the nearest aligned label. A single
        # control may contain multiple OCR fragments (for example icon + text).
        contained = [row for row in matches
                     if intersection(control["box"], text_lines[row[2]]["box"])
                     / max(1, box_area(text_lines[row[2]]["box"])) > 0.55]
        selected = contained or (sorted(matches)[:1] if matches else [])
        if contained and not any(re.search(r"[A-Za-z0-9]{2,}",
                                           text_lines[row[2]]["label"])
                                 for row in contained):
            adjacent = [row for row in sorted(matches) if row not in contained]
            if adjacent:
                selected = contained + adjacent[:1]
        if selected:
            selected.sort(key=lambda row: text_lines[row[2]]["box"][0])
            control["label"] = normalize_text(" ".join(
                text_lines[row[2]]["label"] for row in selected))
            control["source"] = "omniparser+ocr"
            unused.difference_update(row[2] for row in selected)
    return [text_lines[index] for index in sorted(unused)]


def caption_controls(image, controls, model_dir, batch_size=8):
    pending = [control for control in controls if not control["label"]]
    if not pending:
        return
    try:
        import torch
        from transformers import AutoModelForCausalLM, AutoProcessor
    except ImportError:
        die("caption runtime is missing (install transformers and PyTorch)")
    if not os.path.isfile(os.path.join(model_dir, "model.safetensors")):
        die("caption checkpoint is missing: %s" % model_dir)
    processor = AutoProcessor.from_pretrained(
        model_dir, trust_remote_code=True, local_files_only=True)
    model = AutoModelForCausalLM.from_pretrained(
        model_dir, torch_dtype=torch.float32, trust_remote_code=True,
        local_files_only=True).eval()
    crops = []
    for control in pending:
        x1, y1, x2, y2 = control["box"]
        padding = max(4, round(max(x2 - x1, y2 - y1) * 0.12))
        crops.append(image.crop((max(0, x1 - padding), max(0, y1 - padding),
                                 min(image.width, x2 + padding),
                                 min(image.height, y2 + padding))).resize((64, 64)))
    captions = []
    with torch.inference_mode():
        for offset in range(0, len(crops), batch_size):
            batch = crops[offset:offset + batch_size]
            inputs = processor(
                images=batch, text=["<CAPTION>"] * len(batch),
                return_tensors="pt", do_resize=False)
            generated = model.generate(
                input_ids=inputs["input_ids"],
                pixel_values=inputs["pixel_values"], max_new_tokens=20,
                num_beams=1, do_sample=False, early_stopping=False)
            captions.extend(processor.batch_decode(
                generated, skip_special_tokens=True))
    for control, caption in zip(pending, captions):
        control["label"] = normalize_text(caption) or "unlabelled control"
        control["source"] = "omniparser+florence"


def classify_kind(element):
    if not element["interactive"]:
        return "text"
    label = element["label"].lower()
    aliases = [
        ("check", "checkbox"), ("radio", "radio"), ("slider", "slider"),
        ("text field", "field"), ("input", "field"), ("tab", "tab"),
        ("button", "button"), ("menu", "menu"), ("toggle", "toggle"),
    ]
    for word, kind in aliases:
        if word in label:
            return kind
    return "control"


def annotate(image, elements, path):
    output = image.copy()
    draw = ImageDraw.Draw(output)
    font = ImageFont.load_default(size=max(12, round(image.width / 110)))
    for element in elements:
        color = "#00e5ff" if element["interactive"] else "#ffd740"
        width = max(2, round(image.width / 800))
        draw.rectangle(element["box"], outline=color, width=width)
        label = "@%d %s" % (element["id"], element["kind"])
        if element["label"]:
            label += " " + element["label"][:36]
        left, top = element["box"][:2]
        text_box = draw.textbbox((left, top), label, font=font,
                                 stroke_width=1)
        text_width = text_box[2] - text_box[0] + 6
        text_height = text_box[3] - text_box[1] + 4
        label_top = max(0, top - text_height)
        draw.rectangle((left, label_top, min(image.width, left + text_width),
                        label_top + text_height), fill="#111111")
        draw.text((left + 3, label_top + 1), label, fill=color, font=font,
                  stroke_width=1, stroke_fill="#111111")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    output.save(path, "PNG", optimize=True)


def compact_line(element):
    x1, y1, x2, y2 = element["box"]
    label = json.dumps(element["label"], ensure_ascii=False)
    marker = "*" if element["interactive"] else "-"
    return "@%d%s %s %.2f %d,%d,%dx%d %s" % (
        element["id"], marker, element["kind"], element["confidence"],
        x1, y1, x2 - x1, y2 - y1, label)


def inspect(args):
    started = time.monotonic()
    full_image, full_digest, _ = capture_frame()
    geometry = app_geometry(args.app)
    if geometry:
        offset_x, offset_y, width, height = geometry
        image = full_image.crop((offset_x, offset_y,
                                 offset_x + width, offset_y + height))
        digest = hashlib.sha256(image.tobytes()).hexdigest()
    else:
        image, digest = full_image, full_digest
    detector_path = os.path.join(args.model_dir, "icon_detect", "model.pt")
    controls = detect_controls(
        full_image, detector_path, args.confidence, args.image_size)
    if geometry:
        x1, y1, width, height = geometry
        x2, y2 = x1 + width, y1 + height
        controls = [control for control in controls
                    if x1 <= center(control["box"])[0] < x2
                    and y1 <= center(control["box"])[1] < y2]
        for control in controls:
            control["box"] = [control["box"][0] - x1,
                              control["box"][1] - y1,
                              control["box"][2] - x1,
                              control["box"][3] - y1]
    texts = ocr_lines(full_image, args.ocr_confidence)
    if geometry:
        x1, y1, width, height = geometry
        x2, y2 = x1 + width, y1 + height
        texts = [text for text in texts
                 if x1 <= center(text["box"])[0] < x2
                 and y1 <= center(text["box"])[1] < y2]
        for text in texts:
            text["box"] = [text["box"][0] - x1, text["box"][1] - y1,
                           text["box"][2] - x1, text["box"][3] - y1]
    remaining_text = fuse_text(controls, texts, image.width)
    if not args.no_caption:
        caption_controls(image, controls,
                         os.path.join(args.model_dir, "icon_caption"),
                         args.caption_batch_size)
    elements = controls + remaining_text
    for element in elements:
        element["kind"] = classify_kind(element)
    elements.sort(key=lambda element: (
        not element["interactive"], element["box"][1], element["box"][0]))
    offset_x, offset_y = geometry[:2] if geometry else (0, 0)
    for index, element in enumerate(elements):
        element["id"] = index
        element["local_box"] = element["box"]
        element["box"] = [element["box"][0] + offset_x,
                          element["box"][1] + offset_y,
                          element["box"][2] + offset_x,
                          element["box"][3] + offset_y]
        element["center"] = list(center(element["box"]))
    # Draw in crop coordinates, but preserve absolute coordinates in output.
    drawn = []
    for element in elements:
        copy = dict(element)
        copy["box"] = copy["local_box"]
        drawn.append(copy)
    annotation = os.path.abspath(args.annotate)
    annotate(image, drawn, annotation)
    scene = {
        "schema": 1, "captured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                   time.gmtime()),
        "frame_sha256": digest, "app": args.app, "geometry": geometry,
        "width": image.width, "height": image.height,
        "model": "microsoft/OmniParser-v2.0", "elements": elements,
        "annotation": annotation,
        "elapsed_ms": round((time.monotonic() - started) * 1000),
    }
    Path(args.scene).parent.mkdir(parents=True, exist_ok=True)
    with open(args.scene, "w") as handle:
        json.dump(scene, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    if args.json:
        print(json.dumps(scene, indent=2, ensure_ascii=False))
    else:
        print("frame %dx%d sha=%s elements=%d interactive=%d ms=%d" % (
            image.width, image.height, digest[:12], len(elements),
            sum(element["interactive"] for element in elements),
            scene["elapsed_ms"]))
        for element in elements:
            print(compact_line(element))
        print("annotated=%s scene=%s" % (annotation,
                                         os.path.abspath(args.scene)))
    if args.expect_text:
        haystack = normalize_text(" ".join(
            element["label"] for element in
            sorted(elements, key=lambda element: (
                element["box"][1], element["box"][0]))))
        if searchable_text(args.expect_text) not in searchable_text(haystack):
            die("expected visual text %r was not found" % args.expect_text)
        print("visual text assertion: PASS (%s)" % args.expect_text)
    if args.expect_elements is not None:
        if len(elements) < args.expect_elements:
            die("expected at least %d visual elements, found %d" %
                (args.expect_elements, len(elements)))
        print("visual element assertion: PASS (%d >= %d)" %
              (len(elements), args.expect_elements))
    if args.expect_interactive is not None:
        interactive_count = sum(element["interactive"]
                                for element in elements)
        if interactive_count < args.expect_interactive:
            die("expected at least %d interactive elements, found %d" %
                (args.expect_interactive, interactive_count))
        print("visual interactive assertion: PASS (%d >= %d)" %
              (interactive_count, args.expect_interactive))
    if args.show:
        subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), "_show", annotation],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)


def load_scene(path):
    try:
        with open(path) as handle:
            return json.load(handle)
    except (OSError, ValueError) as exc:
        die("cannot read scene %s (%s); run `ui-vision inspect` first" %
            (path, exc))


def resolve_scene_target(scene, target):
    elements = scene["elements"]
    if re.fullmatch(r"@?\d+", target):
        wanted = int(target.lstrip("@"))
        matches = [item for item in elements if item["id"] == wanted]
    else:
        needle = target.lower()
        matches = [item for item in elements if item["interactive"]
                   and needle in item["label"].lower()]
        exact = [item for item in matches if item["label"].lower() == needle]
        if exact:
            matches = exact
    if not matches:
        die("cached scene has no interactive element matching %r" % target)
    if len(matches) > 1:
        die("cached scene target %r is ambiguous: %s" % (
            target, ", ".join("@%d %s" % (item["id"], item["label"])
                              for item in matches)))
    if not matches[0]["interactive"]:
        die("@%d is text, not an interactable region" % matches[0]["id"])
    return matches[0]


def click(args):
    scene = load_scene(args.scene)
    target = resolve_scene_target(scene, args.target)
    if not args.force:
        _image, digest, geometry = capture_frame(scene.get("app"))
        if digest != scene.get("frame_sha256") or geometry != scene.get("geometry"):
            die("cached scene is stale; run `ui-vision inspect%s` again" %
                (" --app " + scene["app"] if scene.get("app") else ""))
    x, y = target["center"]
    argv = ["wlpointer", "move-click", str(x), str(y)]
    if args.button != "left":
        argv.append(args.button)
    run(argv)
    print("clicked @%d %s at %d,%d" % (
        target["id"], json.dumps(target["label"], ensure_ascii=False), x, y))


def show_snapshot(path):
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import Gdk, GdkPixbuf, GLib, Gtk
    except (ImportError, ValueError):
        die("snapshot viewer requires GTK3 Python bindings")
    window = Gtk.Window(title="UI Vision Snapshot")
    window.set_role("ui-vision-snapshot")
    window.connect("destroy", Gtk.main_quit)
    display = Gdk.Display.get_default()
    monitor = display.get_primary_monitor() or display.get_monitor(0)
    geometry = monitor.get_geometry()
    max_width = max(640, geometry.width - 40)
    max_height = max(480, geometry.height - 80)
    source = Image.open(path).convert("RGB")
    pixbuf = GdkPixbuf.Pixbuf.new_from_bytes(
        GLib.Bytes.new(source.tobytes()), GdkPixbuf.Colorspace.RGB, False, 8,
        source.width, source.height, source.width * 3)
    ratio = min(1, max_width / pixbuf.get_width(), max_height / pixbuf.get_height())
    if ratio < 1:
        pixbuf = pixbuf.scale_simple(round(pixbuf.get_width() * ratio),
                                     round(pixbuf.get_height() * ratio),
                                     GdkPixbuf.InterpType.BILINEAR)
    window.add(Gtk.Image.new_from_pixbuf(pixbuf))
    window.connect("key-press-event", lambda win, event:
                   win.destroy() if Gdk.keyval_name(event.keyval) == "Escape"
                   else False)
    window.show_all()
    Gtk.main()


GUIDE = """\
Analyze exactly one current Wayland frame with local OmniParser V2 + OCR +
icon captions. IDs marked `*` are interactable; `-` denotes visible text.

  ui-vision inspect                       full screen, compact agent output
  ui-vision inspect --app demo            crop to one sway window
  ui-vision inspect --annotate /tmp/a.png save the labelled screenshot
  ui-vision inspect --show                show that snapshot on the display
  ui-vision inspect --json                rich machine-readable scene
  ui-vision inspect --expect-text Saved   assert OCR/caption text is visible
  ui-vision inspect --expect-interactive 50
                                              assert a minimum scene density
  ui-vision click @7                      click a cached interactable ID
  ui-vision click Submit                  click a unique cached label

`click` refuses to act if the cursor-free frame changed since `inspect`; inspect
again instead of trusting stale pixels. Use the accessibility-first `ui` tool
when AT-SPI exposes good selectors/state, and this tool for canvases, Wine,
custom rendering, broken accessibility, or a quick visual cross-check.
"""


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "_show":
        show_snapshot(sys.argv[2])
        return
    parser = argparse.ArgumentParser(
        prog="ui-vision", formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=GUIDE)
    parser.add_argument("--model-dir", default=DEFAULT_MODEL_DIR,
                        help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="command", required=True)
    inspect_parser = sub.add_parser("inspect", help="classify one current frame")
    inspect_parser.add_argument("--app", help="crop to matching sway app/title")
    inspect_parser.add_argument("--annotate", default=DEFAULT_ANNOTATION)
    inspect_parser.add_argument("--scene", default=DEFAULT_SCENE)
    inspect_parser.add_argument("--json", action="store_true")
    inspect_parser.add_argument("--show", action="store_true")
    inspect_parser.add_argument("--expect-text",
                                help="exit nonzero unless fused text contains it")
    inspect_parser.add_argument("--expect-elements", type=int,
                                help="exit nonzero below this element count")
    inspect_parser.add_argument("--expect-interactive", type=int,
                                help="exit nonzero below this control count")
    inspect_parser.add_argument("--no-caption", action="store_true",
                                help="skip Florence captions for icon-only boxes")
    inspect_parser.add_argument("--confidence", type=float, default=0.05)
    inspect_parser.add_argument("--ocr-confidence", type=float, default=25)
    inspect_parser.add_argument("--image-size", type=int, default=1600)
    inspect_parser.add_argument("--caption-batch-size", type=int, default=8)
    click_parser = sub.add_parser("click", help="click a cached visual element")
    click_parser.add_argument("target", help="ID such as @7, or unique label")
    click_parser.add_argument("--scene", default=DEFAULT_SCENE)
    click_parser.add_argument("--button", default="left",
                              choices=["left", "right", "middle"])
    click_parser.add_argument("--force", action="store_true",
                              help="permit acting after the frame changed")
    args = parser.parse_args()
    if args.command == "inspect":
        inspect(args)
    else:
        click(args)


if __name__ == "__main__":
    main()
