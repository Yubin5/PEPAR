"""PEPAR 외부 OCR 서버 (RapidOCR PP-OCRv5 ONNX). GET /health, POST /ocr?lang=..."""

from email.parser import BytesParser
from email.policy import default as email_policy
import io
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import numpy as np
from PIL import Image, ImageOps

# PEPAR 언어 코드 -> RapidOCR PP-OCRv5 인식 프로파일
LANG_TO_PROFILE = {
    "auto": "ch",
    "en": "en",
    "zh": "ch",
    "ja": "ch",
    "ko": "korean",
    "es": "latin",
    "fr": "latin",
    "de": "latin",
    "latin": "latin",
}
SUPPORTED_LANGS = ["en", "zh", "ja", "ko", "es", "fr", "de"]
MAX_BODY = 25 * 1024 * 1024

_MODEL_TYPE = os.environ.get("OCR_MODEL_TYPE", "mobile").strip().lower()
_engines: dict[str, object] = {}
_executor = ThreadPoolExecutor(max_workers=1)


def _build_engine(profile: str):
    from rapidocr import EngineType, LangDet, ModelType, OCRVersion, RapidOCR

    model_type = ModelType.SERVER if _MODEL_TYPE == "server" else ModelType.MOBILE
    # PP-OCRv5 korean/latin은 mobile 가중치만 제공되므로 안전하게 폴백
    rec_model_type = model_type if profile == "ch" else ModelType.MOBILE
    params = {
        "Global.use_cls": False,
        "Det.engine_type": EngineType.ONNXRUNTIME,
        "Det.lang_type": LangDet.CH,
        "Det.model_type": model_type,
        "Det.ocr_version": OCRVersion.PPOCRV5,
        "Rec.engine_type": EngineType.ONNXRUNTIME,
        "Rec.lang_type": profile,
        "Rec.model_type": rec_model_type,
        "Rec.ocr_version": OCRVersion.PPOCRV5,
    }
    model_dir = os.environ.get("OCR_MODEL_DIR", "").strip()
    if model_dir:
        os.makedirs(model_dir, exist_ok=True)
        params["Global.model_root_dir"] = model_dir
    print(f"[pepar-ocr] 로딩: profile={profile} (det={model_type.value}, rec={rec_model_type.value})", flush=True)
    return RapidOCR(params=params)


def get_engine(profile: str):
    if profile not in _engines:
        _engines[profile] = _build_engine(profile)
    return _engines[profile]


def _extract_result(res) -> list[dict]:
    """rapidocr v3(RapidOCROutput)와 구버전 튜플 결과를 모두 표준 lines 목록으로 바꾼다."""
    lines = []
    if res is None:
        return lines
    # rapidocr v3: RapidOCROutput(boxes, txts, scores)
    boxes = getattr(res, "boxes", None)
    txts = getattr(res, "txts", None)
    scores = getattr(res, "scores", None)
    if boxes is not None and txts is not None:
        scores = scores if scores is not None else [1.0] * len(txts)
        for box, txt, sc in zip(boxes, txts, scores):
            xs = [float(pt[0]) for pt in box]
            ys = [float(pt[1]) for pt in box]
            lines.append(
                {
                    "text": str(txt),
                    "box": [round(min(xs)), round(min(ys)), round(max(xs)), round(max(ys))],
                    "score": round(float(sc), 4),
                }
            )
        return lines
    # 호환 폴백: ([(box, txt, score), ...], elapse)
    raw = res[0] if isinstance(res, tuple) else res
    if isinstance(raw, list):
        for entry in raw:
            if len(entry) >= 3:
                box, txt, sc = entry[0], entry[1], entry[2]
                xs = [float(pt[0]) for pt in box]
                ys = [float(pt[1]) for pt in box]
                lines.append(
                    {
                        "text": str(txt),
                        "box": [round(min(xs)), round(min(ys)), round(max(xs)), round(max(ys))],
                        "score": round(float(sc), 4),
                    }
                )
    return lines


def run_ocr(image_bytes: bytes, lang: str = "auto") -> dict:
    profile = LANG_TO_PROFILE.get(lang)
    if profile is None:
        raise ValueError(f"unsupported language: {lang}")
    img = Image.open(io.BytesIO(image_bytes))
    img = ImageOps.exif_transpose(img).convert("RGB")
    w, h = img.size
    arr = np.asarray(img)
    t0 = time.time()
    res = _executor.submit(lambda: get_engine(profile)(arr)).result()
    ms = round((time.time() - t0) * 1000)
    return {
        "width": w,
        "height": h,
        "lang": lang,
        "profile": profile,
        "ms": ms,
        "lines": _extract_result(res),
    }


def _read_image_payload(handler: BaseHTTPRequestHandler) -> bytes:
    length = int(handler.headers.get("Content-Length") or "0")
    if length <= 0:
        raise ValueError("empty request body")
    if length > MAX_BODY:
        raise ValueError(f"payload too large (max {MAX_BODY // 1024 // 1024}MB)")
    ctype = handler.headers.get("Content-Type", "")
    raw = handler.rfile.read(length)
    if ctype.startswith("multipart/form-data"):
        msg = BytesParser(policy=email_policy).parsebytes(
            f"Content-Type: {ctype}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1") + raw
        )
        if msg.is_multipart():
            for part in msg.iter_parts():
                if part.get_param("name", header="content-disposition") in ("image", "file"):
                    data = part.get_payload(decode=True)
                    if data:
                        return data
        raise ValueError("missing image field in multipart upload")
    return raw


class Handler(BaseHTTPRequestHandler):
    def _json(self, code: int, body: dict):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/health":
            self._json(
                200,
                {
                    "ok": True,
                    "engine": f"rapidocr-ppocrv5-{_MODEL_TYPE}",
                    "supported_langs": SUPPORTED_LANGS,
                    "profiles": LANG_TO_PROFILE,
                    "loaded_profiles": sorted(_engines.keys()),
                },
            )
            return
        self._json(404, {"error": "not found"})

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path != "/ocr":
            self._json(404, {"error": "not found"})
            return
        q = parse_qs(parsed.query)
        lang = (q.get("lang") or ["auto"])[0].strip().lower() or "auto"
        if lang not in LANG_TO_PROFILE:
            self._json(400, {"error": f"unsupported language: {lang}", "supported_langs": SUPPORTED_LANGS})
            return
        try:
            payload = _read_image_payload(self)
            result = run_ocr(payload, lang)
        except ValueError as e:
            self._json(400, {"error": str(e), "supported_langs": SUPPORTED_LANGS})
            return
        except Exception as e:  # noqa: BLE001
            self._json(500, {"error": f"{type(e).__name__}: {e}"})
            return
        self._json(200, result)

    def log_message(self, fmt, *args):
        print(f"[pepar-ocr] {self.address_string()} {fmt % args}", flush=True)


def main():
    host = os.environ.get("OCR_HOST", "127.0.0.1")
    port = int(os.environ.get("OCR_PORT", "8780"))
    preload = [p.strip() for p in os.environ.get("OCR_PRELOAD", "").split(",") if p.strip()]
    for p in preload:
        if p in set(LANG_TO_PROFILE.values()):
            _executor.submit(get_engine, p).result()
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"[pepar-ocr] listening on http://{host}:{port} (model={_MODEL_TYPE})", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
