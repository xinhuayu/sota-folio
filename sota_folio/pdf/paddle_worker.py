"""Offline PP-OCRv6 CPU worker. Native libraries stay outside the GUI process."""
import hashlib
import os
import json
import math
import sys
from pathlib import Path

PACK = Path(__file__).resolve().parents[2] / "runtime" / "ocr"
HASHES = {
    "small_det.onnx": "d73e0058b7a8086bbd57f3d10b8bcd4ff95363f67e06e2762b5e814fe9c9410e",
    "small_rec.onnx": "5435fd747c9e0efe15a96d0b378d5bd157e9492ed8fd80edf08f30d02fa24634",
    "medium_rec.onnx": "9c09abf0957f7968c7586464b7397b84ad2387a0497a351af40e9acc71b673ba",
    "small.txt": "b8b5cba807b350e112ac056c44177c87fc8c394d244f69660cda4d8102c85ae3",
}


def verified(name):
    path = PACK / name
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != HASHES[name]:
            raise ValueError("Invalid OCR model " + name)
    return path


def session(name):
    options = ort.SessionOptions()
    options.intra_op_num_threads = {"2": 2, "3": 1, "4": 2}.get(os.environ.get("SOTA_BATCH_SIZE"), 4)
    options.inter_op_num_threads = 1
    options.enable_cpu_mem_arena = False
    return ort.InferenceSession(str(verified(name)), options, providers=["CPUExecutionProvider"])


def infer(model, batch):
    return model.run(None, {model.get_inputs()[0].name: batch})[0]


def boxes(image, detector):
    h, w = image.shape[:2]
    scale = min(1, 1536 / max(h, w))
    width, height = (max(32, round(side * scale / 32) * 32) for side in (w, h))
    pixels = cv2.resize(image, (width, height)).astype("float32") / 255
    pixels -= (.485, .456, .406)
    pixels /= (.229, .224, .225)
    prob = infer(detector, pixels.transpose(2, 0, 1)[None])[0, 0]
    contours, _ = cv2.findContours((prob > .20).astype("uint8"), cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    for contour in contours[:3000]:
        rect = cv2.minAreaRect(contour)
        a, b = rect[1]
        if min(a, b) < 3:
            continue
        corners = cv2.boxPoints(rect)
        x, y, dx, dy = cv2.boundingRect(corners)
        x, y = max(0, x), max(0, y)
        patch = prob[y:y+dy, x:x+dx]
        mask = np.zeros(patch.shape, dtype="uint8")
        cv2.fillPoly(mask, [(corners - (x, y)).astype("int32")], 1)
        if cv2.mean(patch, mask)[0] < .45:
            continue
        offset = pyclipper.PyclipperOffset()
        offset.AddPath(corners.tolist(), pyclipper.JT_ROUND, pyclipper.ET_CLOSEDPOLYGON)
        expanded = offset.Execute(1.4 * a * b / (2 * (a + b)))
        if len(expanded) != 1:
            continue
        polygon = cv2.boxPoints(cv2.minAreaRect(np.array(expanded[0], dtype="float32")))
        polygon = np.clip(np.rint(polygon * (w / width, h / height)), 0, (w - 1, h - 1))
        left, right = np.split(polygon[polygon[:, 0].argsort()], 2)
        tl, bl = left[left[:, 1].argsort()]
        tr, br = right[right[:, 1].argsort()]
        yield np.array([tl, tr, br, bl], dtype="float32")


def crop(image, box):
    w, h = (int(np.linalg.norm(box[i] - box[0])) for i in (1, 3))
    if min(w, h) < 4 or w*h > 8_000_000:
        return None
    target = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
    matrix = cv2.getPerspectiveTransform(box, target)
    region = cv2.warpPerspective(image, matrix, (w, h), flags=cv2.INTER_CUBIC,
                                 borderMode=cv2.BORDER_REPLICATE)
    return np.rot90(region) if h >= 1.5*w else region


def recognize(model, crops, keys):
    # CTC decoding. Keep the weakest character as well as the line mean.
    widths = [min(3200, math.ceil(48 * c.shape[1] / c.shape[0])) for c in crops]
    order = sorted(range(len(crops)), key=widths.__getitem__)
    readings = [None] * len(crops)
    for first in range(0, len(order), 6):
        ids = order[first:first+6]
        batch = np.zeros((len(ids), 3, 48, max(320, widths[ids[-1]])), dtype="float32")
        for j, i in enumerate(ids):
            resized = cv2.resize(crops[i], (widths[i], 48))
            batch[j, :, :, :widths[i]] = resized.transpose(2, 0, 1).astype("float32") / 127.5 - 1
        predictions = infer(model, batch)
        for i, scores in zip(ids, predictions):
            tokens = scores.argmax(axis=1)
            selected = (tokens != 0) & np.r_[True, tokens[1:] != tokens[:-1]]
            confidences = scores[np.flatnonzero(selected), tokens[selected]]
            text = "".join(keys[t] for t in tokens[selected]).strip()
            readings[i] = ((text, float(confidences.mean()), float(confidences.min()))
                           if text else ("", 0., 0.))
        del predictions
    return readings


def uncertain(reading):
    return reading[1] < .90 or reading[2] < .75


def prefer_retry(old, new):
    # Confidence is a heuristic. Avoid substituting a much shorter partial line.
    return (bool(new[0]) and new[1] >= .75 and new[1] > old[1] + .015
            and new[2] >= old[2] and len(new[0]) >= .75 * len(old[0]))


def prose_retry(base, other):
    """Limit extra raster work to doubtful Chinese prose, excluding short labels."""
    return (base[0] != other[0] and base[2] < .55 and other[1] >= .8
            and sum("一" <= ch <= "鿿" for ch in base[0]) >= 10)


def alternate_lines(reader, crops, indices):
    # Separate touching strokes on one pass and give clipped lines breathing
    # room on another. The original raster remains untouched for artwork.
    if not indices:
        return {}
    thin = [cv2.dilate(crops[i], np.ones((2, 2), np.uint8)) for i in indices]
    padded = [cv2.copyMakeBorder(crops[i], 2, 2, 3, 3, cv2.BORDER_CONSTANT,
                                 value=(255, 255, 255)) for i in indices]
    softened = [cv2.GaussianBlur(crops[i], (5, 5), .6) for i in indices]
    a = recognize(reader.small, thin, reader.keys)
    b = recognize(reader.medium, padded + softened, reader.keys)
    return {i: (a[j], b[j], b[j+len(indices)]) for j, i in enumerate(indices)}


def horizontal_glyphs(region):
    """Reassemble separated upright glyphs for an independent horizontal read."""
    gray = cv2.cvtColor(region, cv2.COLOR_BGR2GRAY)
    _, ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    # Skip decorative side rules and adjacent emphasis marks when finding gaps.
    margin = max(1, region.shape[1]//5)
    occupied = np.flatnonzero((ink[:, margin:-margin] > 0).sum(axis=1) >= 2)
    width = region.shape[1]
    groups = np.split(occupied, np.flatnonzero(np.diff(occupied) > max(2, width * .08)) + 1)
    tiles = []
    for group in groups:
        if len(group) < 2:
            continue
        piece = region[group[0]:group[-1]+1]
        if np.count_nonzero(ink[group[0]:group[-1]+1].any(axis=0)) < width*.32:
            continue
        if len(piece) > width * 1.22:
            return None
        tile = np.full((max(width, len(piece)), width, 3), 255, dtype=np.uint8)
        start = (len(tile)-len(piece))//2
        tile[start:start+len(piece)] = piece
        tiles.append(cv2.resize(tile, (48, 48)))
    return np.concatenate(tiles, axis=1) if len(tiles) >= 3 else None


def upright_readings(reader, vertical, retry, crops, readings):
    upright = {}
    for i in retry:
        text, mean, _ = readings[i]
        if i in vertical and len(text) <= 16 and mean < .94 and all("一" <= c <= "鿿" for c in text):
            strip = horizontal_glyphs(np.rot90(crops[i], -1))
            if strip is not None:
                upright[i] = strip
    votes = {}
    if upright:
        first = recognize(reader.small, list(upright.values()), reader.keys)
        second = recognize(reader.medium, list(upright.values()), reader.keys)
        for i, a, b in zip(upright, first, second):
            options = ["".join(c for c in reading[0] if "一" <= c <= "鿿") for reading in (a, b)]
            if all(len(t) == len(readings[i][0]) for t in options) and min(a[1], b[1]) >= .84:
                votes[i] = options
    return votes


class Reader:
    def __init__(self):
        self.keys = [""] + verified("small.txt").read_text("utf8").split("\n") + [" "]
        self.det = session("small_det.onnx")
        self.small = session("small_rec.onnx")
        self.medium = None

    def page(self, image):
        regions, crops = [], []
        for box in boxes(image, self.det):
            region = crop(image, box)
            if region is not None:
                regions.append(box)
                crops.append(region)
        readings = recognize(self.small, crops, self.keys)
        # Short bylines and dense upright columns need another reading even
        # when a single bad glyph is masked by a high line mean.
        vertical = {i for i, box in enumerate(regions)
                    if float(np.ptp(box[:, 1])) > 3 * float(np.ptp(box[:, 0]))
                    and sum("一" <= ch <= "鿿" for ch in readings[i][0]) >= 3}
        retry = [i for i, r in enumerate(readings)
                 if uncertain(r) or (i in vertical and r[2] < .86)]
        stats = dict(uncertain=len(retry), retried=0, changed=0)
        alternatives = {}
        upright_votes = {}
        if retry and self.medium is not False:
            try:
                if self.medium is None:
                    self.medium = session("medium_rec.onnx")
                second = recognize(self.medium, [crops[i] for i in retry], self.keys)
                stats["retried"] = len(second)
                pairs = dict(zip(retry, second))
                difficult = [i for i in retry if prose_retry(readings[i], pairs[i])
                             or (i in vertical and readings[i][0] != pairs[i][0]
                                 and len(readings[i][0]) == len(pairs[i][0])
                                 and pairs[i][1] >= .80)]
                try:
                    extras = alternate_lines(self, crops, difficult)
                except Exception as exc:
                    print("Extra scan pass unavailable:", type(exc).__name__, file=sys.stderr)
                    extras = {}
                # A vertical column read sideways can make both models miss the
                # same character. Retry short, weak labels upright. Require both
                # models to agree on every Han glyph and preserve the length.
                try:
                    upright_votes = upright_readings(self, vertical, retry, crops, readings)
                except Exception as exc:
                    print("Upright retry unavailable:", type(exc).__name__, file=sys.stderr)
                for i, replacement in pairs.items():
                    original = readings[i]
                    if prefer_retry(readings[i], replacement):
                        stats["changed"] += int(readings[i][0] != replacement[0])
                        readings[i] = replacement
                    if i in extras:
                        alternatives[i] = [t for t, mean, _ in (original, replacement, *extras[i])
                                           if mean >= .80 and len(t) == len(readings[i][0])]
            except Exception as exc:
                self.medium = False
                print("Medium unavailable:", type(exc).__name__, file=sys.stderr)
        rows = []
        for i, (box, (text, confidence, _)) in enumerate(zip(regions, readings)):
            if confidence < .25 or not text:
                continue
            x, y = box.min(axis=0).tolist()
            right, bottom = box.max(axis=0).tolist()
            rows.append(dict(text=text, confidence=confidence, x=x, y=y, right=right, bottom=bottom))
            if i in upright_votes:
                rows[-1]["upright"] = upright_votes[i]
            if len(alternatives.get(i, ())) >= 3:
                rows[-1]["alternatives"] = alternatives[i]
        rows.sort(key=lambda row: (row["y"], row["x"]))
        from .vertical_type import annotate
        try:
            annotate(rows,image)
        except (ValueError, IndexError, ArithmeticError, cv2.error):
            stats["vertical_type_skipped"]=1
        return dict(rows=rows, stats=stats)


def main(source, output):
    global cv2, np, ort, pyclipper
    sys.path.insert(0, str(PACK / "lib"))
    import cv2
    import numpy as np
    import onnxruntime as ort
    import pyclipper
    cv2.setNumThreads(1)
    reader = Reader()
    for path in sorted(source.glob("*.png")):
        try:
            image = cv2.imdecode(np.frombuffer(path.read_bytes(), dtype="uint8"), cv2.IMREAD_COLOR)
            result = reader.page(image)
            path_out = output / path.with_suffix(".json").name
            path_out.with_suffix(".tmp").write_text(json.dumps(result), encoding="utf8")
            path_out.with_suffix(".tmp").replace(path_out)
        except Exception as exc:
            print("Page failed:", path.stem, type(exc).__name__, file=sys.stderr)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
