"""Number-plate reading (ANPR) for the entry gate, built only from ready-made pretrained models.

  1. Plate detector: YOLOv9 plate model from `fast-alpr` / `open-image-models` (small ONNX file, downloads itself).
  2. Text reader:    EasyOCR (pretrained), run on the cropped plate.
  3. Clean-up:       removes the "IND" strip text and fixes look-alike characters (O/0, I/1, B/8 ...) using the
                     Indian plate layout.

If the detector is not installed, EasyOCR reads the whole photo instead. If neither is installed, the operator types the plate.
Install:  pip install easyocr "fast-alpr[onnx]"
"""
from __future__ import annotations

import re
from collections import Counter
from functools import lru_cache

import cv2
import numpy as np

from core import normalize_plate

ALLOWED = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
STATES = set("AN AP AR AS BR CH CG DD DL DN GA GJ HP HR JH JK KA KL LA LD MH ML MN MP MZ NL OD OR PB PY RJ SK TN TR TS UK UP WB".split())
PLATE = re.compile(r"^[A-Z]{2}\d{1,2}[A-Z]{0,3}\d{1,4}$")
BH = re.compile(r"^\d{2}BH\d{4}[A-Z]{1,2}$")
TO_DIGIT = dict(O="0", D="0", Q="0", I="1", L="1", Z="2", S="5", B="8", G="6")
TO_LETTER = {"0": "O", "1": "I", "2": "Z", "5": "S", "8": "B", "6": "G"}


def _convert(s: str, table: dict, ok) -> str:
    return "".join(c if ok(c) else table.get(c, c) for c in s)


def fix_format(t: str) -> str:
    """Fix look-alike characters using the layout: 2 letters, 1-2 digits, 0-3 letters, 1-4 digits."""
    if PLATE.match(t) or BH.match(t) or not 7 <= len(t) <= 11:
        return t
    c = (_convert(t[:2], TO_LETTER, str.isalpha) + _convert(t[2:4], TO_DIGIT, str.isdigit)
         + _convert(t[4:-4], TO_LETTER, str.isalpha) + _convert(t[-4:], TO_DIGIT, str.isdigit))
    return c if PLATE.match(c) else t


def clean_text(raw: str) -> str:
    """OCR text -> best guess of the plate: drop the 'IND' strip text, then fix characters."""
    t = re.sub(r"[^A-Z0-9]", "", raw.upper())
    cands = [t]
    for tok in ("IND", "INI", "IN", "ND"):
        if t.startswith(tok): cands.append(t[len(tok):])
        if tok in t[2:]: cands.append(t[:2] + t[2:].replace(tok, "", 1))
    best = None
    for c in dict.fromkeys(cands):
        f = fix_format(c)
        score = (bool(PLATE.match(f) or BH.match(f)), f[:2] in STATES)
        if best is None or score > best[0]:
            best = (score, f)
    return best[1]


def _score(text: str, conf: float):
    return (bool(PLATE.match(text) or BH.match(text)), text[:2] in STATES, conf)


_ERRORS: list[str] = []


def last_error() -> str:
    """Why the preferred reader could not start (empty if it started fine)."""
    return " | ".join(_ERRORS)


@lru_cache(maxsize=1)
def _engine():
    """Load the models once. Returns (kind, ocr, detector):
       ('easyocr', reader, detector_or_None)  preferred, needs PyTorch
       ('fastalpr', alpr, None)               fallback, ONNX only, no PyTorch
       (None, None, None)                     nothing could be loaded"""
    try:
        import easyocr
        ocr = easyocr.Reader(["en"], gpu=False, verbose=False)
        try:
            from open_image_models import LicensePlateDetector
            det = LicensePlateDetector(detection_model="yolo-v9-t-384-license-plate-end2end")
        except Exception as e:
            det = None
            _ERRORS.append(f"plate detector: {type(e).__name__}: {e}")
        return "easyocr", ocr, det
    except Exception as e:   # ImportError, or OSError when Windows blocks PyTorch
        _ERRORS.append(f"EasyOCR/PyTorch: {type(e).__name__}: {e}")
    try:
        from fast_alpr import ALPR
        alpr = ALPR(detector_model="yolo-v9-t-384-license-plate-end2end", ocr_model="cct-xs-v1-global-model")
        return "fastalpr", alpr, None
    except Exception as e:
        _ERRORS.append(f"fast-alpr: {type(e).__name__}: {e}")
    return None, None, None


def available() -> bool:
    return _engine()[0] is not None


def engine_name() -> str:
    kind, _, det = _engine()
    if kind == "easyocr":
        return "YOLOv9 plate detector + EasyOCR" if det is not None else "EasyOCR (whole photo)"
    if kind == "fastalpr":
        return "fast-alpr (ONNX, no PyTorch)"
    return "none"


def _ocr(ocr, img) -> tuple[str, float]:
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    s = 3 if max(gray.shape) < 400 else 2 if max(gray.shape) < 900 else 1
    if s > 1:
        gray = cv2.resize(gray, None, fx=s, fy=s, interpolation=cv2.INTER_CUBIC)
    res = ocr.readtext(gray, detail=1, paragraph=False, allowlist=ALLOWED)
    res = sorted(res, key=lambda r: (min(p[1] for p in r[0]) // max(1, gray.shape[0] // 6), min(p[0] for p in r[0])))
    if not res:
        return "", 0.0
    return "".join(r[1] for r in res), float(np.mean([r[2] for r in res]))


def read_frame(img: np.ndarray) -> tuple[str, float] | None:
    """BGR image -> (plate text, confidence 0-1) for the most likely plate, or None."""
    kind, ocr, det = _engine()
    if kind is None or img is None:
        return None
    if kind == "fastalpr":
        best = None
        for r in ocr.predict(img):
            if r.ocr is None:
                continue
            conf = r.ocr.confidence
            conf = float(np.mean(conf)) if isinstance(conf, (list, tuple, np.ndarray)) else float(conf)
            text = clean_text(r.ocr.text)
            if text and (best is None or _score(text, conf) > _score(*best)):
                best = (text, conf)
        return best
    H, W = img.shape[:2]
    crops = []
    if det is not None:
        try:
            for d in det.predict(img):
                b = d.bounding_box
                pw, ph = b.x2 - b.x1, b.y2 - b.y1
                x0, y0 = max(0, int(b.x1 - .06 * pw)), max(0, int(b.y1 - .15 * ph))
                x1, y1 = min(W, int(b.x2 + .06 * pw)), min(H, int(b.y2 + .15 * ph))
                if x1 - x0 > 10 and y1 - y0 > 5:
                    crops.append(img[y0:y1, x0:x1])
        except Exception:
            pass
    if not crops:
        crops = [img]                       # detector found nothing: read the whole picture
    best = None
    for c in crops[:3]:
        raw, conf = _ocr(ocr, c)
        text = clean_text(raw)
        if text and (best is None or _score(text, conf) > _score(*best)):
            best = (text, conf)
    return best


def read_plate(image_bytes: bytes) -> str | None:
    """Photo bytes -> plate like 'TN 09 AB 1234', or None if no valid-looking plate."""
    img = cv2.imdecode(np.frombuffer(image_bytes, np.uint8), cv2.IMREAD_COLOR)
    r = read_frame(img)
    return normalize_plate(r[0]) if r else None


def read_plate_video(video_path: str, every: int = 5, max_frames: int = 600) -> str | None:
    """Read every Nth frame of a video and vote: the plate seen most often wins."""
    cap, votes, i = cv2.VideoCapture(video_path), Counter(), 0
    while i < max_frames:
        ok, frame = cap.read()
        if not ok:
            break
        if i % every == 0:
            r = read_frame(frame)
            if r and (PLATE.match(r[0]) or BH.match(r[0])):
                votes[r[0]] += 1
        i += 1
    cap.release()
    return normalize_plate(votes.most_common(1)[0][0]) if votes else None