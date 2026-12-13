"""
This is where scans are read with local OCR. No image ever leaves the computer or goes to a model.

Tesseract is used when it is installed (better layout), otherwise RapidOCR (pip only, no system install).
1. clean the page (upscale, flatten the background)
2. read it upright, and only try the other orientations when the upright reading is poor
3. keep the orientation that reads best, so rotated and upside-down pages are handled
"""
import shutil
from dataclasses import dataclass, field

import cv2
import numpy as np
import pymupdf

from ..config import get_settings

#CONSTANT CONFIG
KEYWORDS = ["BILL OF LADING", "INVOICE", "PACKING", "CUSTOMS", "DECLARATION", "PERMIT", "DELIVERY ORDER",
            "CONSIGNEE", "SHIPPER", "CONTAINER", "WEIGHT", "TOTAL", "IDENTITY", "NOTICE", "VESSEL", "STATUS",
            "DESCRIPTION", "QUANTITY", "B/L", "PORT"]


@dataclass
class OcrLine:
    text: str
    conf: float
    box: tuple  # x0, y0, x1, y1 in page-image pixels


@dataclass
class OcrPage:
    text: str
    conf: float
    rotation: int
    lines: list = field(default_factory=list)
    engine: str = ""
    width: int = 0
    height: int = 0
    image: np.ndarray | None = None


_engine = None


def engine_name():
    settings = get_settings()
    if settings.ocr_engine in ("tesseract", "rapidocr"):
        return settings.ocr_engine
    if settings.tesseract_cmd or shutil.which("tesseract"):
        return "tesseract"
    return "rapidocr"


# ---------- helpers ----------
def _rapid():
    global _engine
    if _engine is None:
        from rapidocr_onnxruntime import RapidOCR
        _engine = RapidOCR()
    return _engine


def page_image(doc:pymupdf.Document, i:int):
    """Returns the page as a grayscale image at roughly 300 dpi, upscaling low-resolution scans."""
    page = doc[i]
    imgs = page.get_images()
    if len(imgs) == 1:
        info = doc.extract_image(imgs[0][0])
        img = cv2.imdecode(np.frombuffer(info["image"], np.uint8), cv2.IMREAD_GRAYSCALE)
        rot = page.rotation
        if rot:
            img = np.rot90(img, -rot // 90).copy()
    else:
        pix = page.get_pixmap(matrix=pymupdf.Matrix(2, 2), colorspace=pymupdf.csGRAY)
        img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.w).copy()
    long_side = max(img.shape)
    if long_side < 3300:
        f = 3300 / long_side
        img = cv2.resize(img, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC)
    return img


def clean(img:np.ndarray):
    # Flattens grey gradients and shadows, then sharpens a little.
    bg = cv2.GaussianBlur(img, (0, 0), 35)
    flat = cv2.divide(img, bg, scale=255)
    blur = cv2.GaussianBlur(flat, (0, 0), 1.2)
    return cv2.addWeighted(flat, 1.5, blur, -0.5, 0)


def _score(text:str, conf:float):
    up = text.upper()
    return sum(up.count(k) for k in KEYWORDS) * 10 + conf * 0.3 + min(len(text.split()), 200) * 0.05


def _tesseract(img:np.ndarray):
    import pytesseract
    settings = get_settings()
    if settings.tesseract_cmd:
        pytesseract.pytesseract.tesseract_cmd = settings.tesseract_cmd
    d = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT, config="--oem 1 --psm 3")
    lines: dict = {}
    for i, w in enumerate(d["text"]):
        if not w.strip():
            continue
        key = (d["block_num"][i], d["par_num"][i], d["line_num"][i])
        x, y, wd, ht = d["left"][i], d["top"][i], d["width"][i], d["height"][i]
        # Two columns often share one Tesseract line; a wide gap starts a new segment.
        seg = 0
        while (key + (seg,)) in lines and x - lines[key + (seg,)]["box"][2] > max(ht, 12) * 2.5:
            seg += 1
        key = key + (seg,)
        ln = lines.setdefault(key, {"words": [], "confs": [], "box": [x, y, x + wd, y + ht]})
        ln["words"].append(w)
        ln["confs"].append(float(d["conf"][i]))
        b = ln["box"]
        ln["box"] = [min(b[0], x), min(b[1], y), max(b[2], x + wd), max(b[3], y + ht)]
    out = [OcrLine(" ".join(l["words"]), float(np.mean(l["confs"])), tuple(l["box"])) for l in lines.values()]
    out.sort(key=lambda l: (l.box[1] // 25, l.box[0]))
    confs = [c for l in lines.values() for c in l["confs"] if c >= 0]
    return "\n".join(l.text for l in out), (float(np.mean(confs)) if confs else 0.0), out


def _rapidocr(img:np.ndarray):
    res, _ = _rapid()(img)
    out = []
    for box, text, conf in res or []:
        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        out.append(OcrLine(text, float(conf) * 100, (int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys)))))
    out.sort(key=lambda l: (l.box[1] // 25, l.box[0]))
    conf = float(np.mean([l.conf for l in out])) if out else 0.0
    return "\n".join(l.text for l in out), conf, out


def _run(img:np.ndarray, eng:str):
    return _tesseract(img) if eng == "tesseract" else _rapidocr(img)


def ocr_page(doc:pymupdf.Document, i:int):
    eng = engine_name()
    base = clean(page_image(doc, i))
    best = None
    # Upright first; only try the other orientations when the upright reading is poor.
    for k in (0, 2, 1, 3):
        img = np.ascontiguousarray(np.rot90(base, k))
        text, conf, lines = _run(img, eng)
        sc = _score(text, conf)
        if best is None or sc > best[0]:
            best = (sc, k, text, conf, lines, img)
        if k == 0 and sc >= 45 and conf >= 70:
            break
    sc, k, text, conf, lines, img = best
    return OcrPage(text=text, conf=conf, rotation=k * 90, lines=lines, engine=eng,
                   width=img.shape[1], height=img.shape[0], image=img)
