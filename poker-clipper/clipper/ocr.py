"""OCR helpers: crop a region of interest and read a chip amount from it."""
from __future__ import annotations

import re
from typing import Optional

import cv2
import numpy as np
import pytesseract

_WHITELIST = "0123456789.,KMBkmb"
_NUM_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*([KMBkmb]?)")
_SUFFIX = {"": 1, "K": 1_000, "M": 1_000_000, "B": 1_000_000_000}


def crop(frame: np.ndarray, roi) -> np.ndarray:
    """roi = [x, y, w, h] as fractions (0..1) of the frame size."""
    h, w = frame.shape[:2]
    x, y, rw, rh = roi
    x0, y0 = int(x * w), int(y * h)
    x1, y1 = int((x + rw) * w), int((y + rh) * h)
    return frame[max(y0, 0):min(y1, h), max(x0, 0):min(x1, w)]


def preprocess(img: np.ndarray, scale: float = 3.0) -> np.ndarray:
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    # Tesseract wants dark text on a light background.
    if np.mean(bw) < 127:
        bw = cv2.bitwise_not(bw)
    return cv2.copyMakeBorder(bw, 10, 10, 10, 10, cv2.BORDER_CONSTANT, value=255)


def parse_amount(text: str) -> Optional[float]:
    """'1,250,000' -> 1250000 ; '2.4M' -> 2400000 ; garbage -> None."""
    text = text.strip().replace(" ", "")
    m = _NUM_RE.search(text)
    if not m:
        return None
    num, suf = m.group(1), m.group(2).upper()
    if suf:
        num = num.replace(",", "")
    else:
        # Treat commas as thousands separators; a lone '.' with 3 digits after
        # is usually also a thousands separator misread.
        num = num.replace(",", "")
        if re.fullmatch(r"\d{1,3}(\.\d{3})+", num):
            num = num.replace(".", "")
    try:
        return float(num) * _SUFFIX[suf]
    except ValueError:
        return None


def read_amount(frame: np.ndarray, roi) -> Optional[float]:
    img = crop(frame, roi)
    if img.size == 0:
        return None
    pre = preprocess(img)
    # psm 7 = one text line; psm 8/10 rescue very short strings such as a lone "0".
    for psm in (7, 8, 10):
        val = parse_amount(pytesseract.image_to_string(
            pre, config=f"--psm {psm} -c tessedit_char_whitelist={_WHITELIST}"))
        if val is not None:
            return val
        if not has_ink(pre):
            return None
    return None


def has_ink(bw: np.ndarray) -> bool:
    """True if the binarised crop contains any dark (text) pixels."""
    return float(np.mean(bw < 128)) > 0.005


def region_present(frame: np.ndarray, roi, min_std: float = 12.0) -> bool:
    """Cheap test that an overlay graphic is on screen (region isn't flat)."""
    img = crop(frame, roi)
    if img.size == 0:
        return False
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return float(gray.std()) >= min_std
