"""이미지 텍스트 인식(외부 OCR API + 비전 LLM 폴백)과 라벨 번역."""

import base64
import hashlib
import io
import json
import re
import sys
import time
from collections import Counter

import requests
from PIL import Image, ImageOps

import config
import layout
import llm
from errors import Cancelled, OCRUnavailable, PeparError

MAX_SIDE = 2048
MAX_UPLOAD = 20 * 1024 * 1024

# 외부 OCR 서버의 신뢰도 기준
MIN_LINE_SCORE = 0.35
AUTO_FALLBACK_SCORE = 0.65
DEFAULT_OCR_LANGS = ("en", "zh", "ja", "ko", "es", "fr", "de")

_HEALTH_TTL = 15.0
_health_cache: dict[str, tuple[float, dict]] = {}

OCR_PROMPT_BASE = (
    "Detect every separate text label in the image (words, lines, captions, labels in diagrams, "
    "text on signs or UI). Group words that belong to the same line or phrase into one label. "
    'Return a JSON array, one object per label: {"text": ..., "box_2d": [ymin, xmin, ymax, xmax]} '
    "with coordinates normalized to 0-1000. Transcribe the text exactly."
)

# 스키마가 없으면 12b가 끝을 못 내고 쓰레기 토큰을 붙인다
OCR_SCHEMA = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "text": {"type": "string"},
            "box_2d": {"type": "array", "items": {"type": "integer"}, "minItems": 4, "maxItems": 4},
        },
        "required": ["text", "box_2d"],
    },
}

# 하위 호환: 기존 코드/테스트에서 ocr.clean / ocr._blocks를 참조할 수 있다
clean = layout.clean
_blocks = layout.group_blocks


def normalize(data: bytes) -> tuple[bytes, str, int, int]:
    """(저장할 바이트, 확장자, 너비, 높이). EXIF 회전을 픽셀에 적용한다 (모델은 EXIF를 무시해 라벨 위치가 어긋난다)."""
    if len(data) > MAX_UPLOAD:
        raise PeparError(f"이미지가 너무 큽니다 (최대 {MAX_UPLOAD // 1024 // 1024}MB).")
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Image.DecompressionBombError as e:
        raise PeparError("이미지 해상도가 너무 큽니다.") from e
    except Exception as e:  # noqa: BLE001
        print(f"[pepar] 이미지 열기 실패: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
        raise PeparError(
            "이미지를 열 수 없습니다. 지원하는 형식(PNG, JPEG, WebP 등)인지, 파일이 손상되지 않았는지 확인해 주세요."
        ) from e
    photo = (img.format or "").upper() in ("JPEG", "MPO")
    img = ImageOps.exif_transpose(img)
    img.thumbnail((MAX_SIDE, MAX_SIDE))
    buf = io.BytesIO()
    if photo:
        img.convert("RGB").save(buf, "JPEG", quality=92)
        ext = "jpg"
    else:
        img.convert("RGBA" if "A" in img.getbands() or img.mode == "P" else "RGB").save(buf, "PNG", optimize=True)
        ext = "png"
    return buf.getvalue(), ext, img.width, img.height


def image_key(data: bytes) -> str:
    return "i-" + hashlib.sha256(data).hexdigest()[:12]


def probe_ocr(ocr_url: str | None = None, fresh: bool = False) -> dict:
    """외부 OCR 서버의 /health를 조회한다. 지원 언어 목록과 엔진 이름을 돌려준다."""
    ep = config.ocr_endpoint(ocr_url) if ocr_url is not None else config.settings["ocr_url"]
    if not ep:
        return {"ok": False, "configured": False, "url": "", "engine": "", "supported_langs": []}
    now = time.time()
    cached = _health_cache.get(ep)
    if not fresh and cached and now - cached[0] < _HEALTH_TTL:
        return dict(cached[1])
    health_url = config.ocr_health_url(ep)
    try:
        r = requests.get(health_url, timeout=3)
        r.raise_for_status()
        body = r.json() if r.content else {}
        if not isinstance(body, dict):
            body = {}
        langs = body.get("supported_langs")
        info = {
            "ok": bool(body.get("ok", True)),
            "configured": True,
            "url": ep,
            "engine": str(body.get("engine") or "external-ocr"),
            "supported_langs": list(langs) if isinstance(langs, list) else None,
        }
    except Exception as e:  # noqa: BLE001
        info = {
            "ok": False,
            "configured": True,
            "url": ep,
            "engine": "",
            "supported_langs": None,
            "error": llm.describe_request_error(e),
        }
    _health_cache[ep] = (now, info)
    return dict(info)


def clear_health_cache():
    _health_cache.clear()


def ocr_supports_lang(src_lang: str, info: dict | None = None) -> bool:
    """외부 OCR 서버가 src_lang을 직접 지원하는지 판단한다. auto는 우선 시도 가능."""
    if not src_lang or src_lang == llm.DEFAULT_SRC_LANG:
        return True
    supported = info.get("supported_langs") if isinstance(info, dict) else None
    if supported is not None:
        return src_lang in supported
    return src_lang in DEFAULT_OCR_LANGS


def _box_to_norm(box, W: float, H: float) -> list[float] | None:
    """[x1, y1, x2, y2] 또는 4점 폴리곤 [[x, y], ...]을 0~1 정규화 좌표로 변환한다."""
    if not isinstance(box, list) or not box:
        return None
    if len(box) == 4 and all(isinstance(v, (int, float)) for v in box):
        x1, y1, x2, y2 = (float(v) for v in box)
    elif len(box) >= 4 and all(isinstance(pt, (list, tuple)) and len(pt) >= 2 for pt in box):
        xs = [float(pt[0]) for pt in box]
        ys = [float(pt[1]) for pt in box]
        x1, y1, x2, y2 = min(xs), min(ys), max(xs), max(ys)
    else:
        return None
    # 이미 0~1 정규화된 좌표인지 판별
    if max(abs(x1), abs(y1), abs(x2), abs(y2)) <= 1.05 and W > 2 and H > 2:
        nx1, ny1, nx2, ny2 = x1, y1, x2, y2
    else:
        nx1, ny1, nx2, ny2 = x1 / W, y1 / H, x2 / W, y2 / H
    nx1, ny1 = max(0.0, min(1.0, nx1)), max(0.0, min(1.0, ny1))
    nx2, ny2 = max(0.0, min(1.0, nx2)), max(0.0, min(1.0, ny2))
    if nx2 <= nx1 or ny2 <= ny1:
        return None
    return [round(nx1, 4), round(ny1, 4), round(nx2, 4), round(ny2, 4)]


def parse_ocr_response(body: dict, fallback_w: int, fallback_h: int) -> tuple[list[dict], list[float]]:
    """외부 OCR 응답({width, height, lines} 또는 {w, h, items})을 PEPAR 라벨 형식으로 바꾼다."""
    W = float(body.get("width") or body.get("w") or fallback_w or 1)
    H = float(body.get("height") or body.get("h") or fallback_h or 1)
    raw_items = body.get("lines")
    if raw_items is None:
        raw_items = body.get("items") or []
    labels, scores = [], []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        text = " ".join(layout.clean(str(item.get("text", item.get("t", "")))).split())
        if not text:
            continue
        score = item.get("score", item.get("s"))
        if score is not None:
            try:
                score_f = float(score)
            except (TypeError, ValueError):
                score_f = None
        else:
            score_f = None
        if score_f is not None and score_f < MIN_LINE_SCORE:
            continue
        norm_box = _box_to_norm(item.get("box", item.get("b")), W, H)
        if norm_box is None:
            continue
        labels.append({"text": text, "box": norm_box})
        if score_f is not None:
            scores.append(score_f)
    return labels, scores


def extract_via_api(data: bytes, W: int, H: int, src_lang: str = "auto", ocr_url: str | None = None) -> tuple[list[dict], float | None]:
    """외부 OCR 서버에 이미지를 보내 (라인 라벨 목록, 평균 신뢰도)를 받는다."""
    ep = config.ocr_endpoint(ocr_url) if ocr_url is not None else config.settings["ocr_url"]
    if not ep:
        raise OCRUnavailable("OCR 서버 주소가 설정되지 않았습니다.")
    if llm.should_stop():
        raise Cancelled
    params = {"lang": src_lang or llm.DEFAULT_SRC_LANG}
    try:
        r = requests.post(
            ep,
            params=params,
            data=data,
            headers={"Content-Type": "application/octet-stream"},
            timeout=120,
        )
        if r.status_code == 400:
            body = r.json() if r.content else {}
            if isinstance(body, dict) and "unsupported" in str(body.get("error", "")).lower():
                return [], 0.0
        r.raise_for_status()
        body = r.json()
    except Cancelled:
        raise
    except requests.RequestException as e:
        raise OCRUnavailable(
            f"OCR 서버({ep})에 연결할 수 없습니다 ({llm.describe_request_error(e)}). 설정 페이지에서 OCR 주소를 확인하거나 비워 두세요."
        ) from e
    except ValueError as e:
        raise OCRUnavailable(f"OCR 서버({ep}) 응답을 해석하지 못했습니다.") from e
    if not isinstance(body, dict):
        raise OCRUnavailable(f"OCR 서버({ep})가 예상하지 않은 형식을 반환했습니다.")
    labels, scores = parse_ocr_response(body, W, H)
    avg_score = (sum(scores) / len(scores)) if scores else None
    return labels, avg_score


def _ocr_prompt(src_lang: str = "auto") -> str:
    if not src_lang or src_lang == llm.DEFAULT_SRC_LANG:
        return OCR_PROMPT_BASE
    return f"The image text is primarily in {llm.lang_prompt_label(src_lang)}. " + OCR_PROMPT_BASE


def _square(img: Image.Image) -> tuple[bytes, float, float]:
    """정사각형으로 채워 보낸다 (12b는 긴 이미지에서 좌표가 수십 px 틀린다). (PNG 바이트, 가로 배율, 세로 배율)."""
    w, h = img.size
    side = max(w, h)
    edge = [img.getpixel((x, y)) for x in range(0, w, max(1, w // 50)) for y in (0, h - 1)]
    edge += [img.getpixel((x, y)) for y in range(0, h, max(1, h // 50)) for x in (0, w - 1)]
    fill = tuple(sorted(c[i] for c in edge)[len(edge) // 2] for i in range(3))
    sq = Image.new("RGB", (side, side), fill)
    sq.paste(img, (0, 0))
    buf = io.BytesIO()
    sq.save(buf, "PNG")
    return buf.getvalue(), side / w, side / h


def extract(model: str, img: Image.Image, src_lang: str = "auto") -> list[dict]:
    """[{text, box: [x1, y1, x2, y2]}]. box는 이미지 크기에 대한 0~1 비율."""
    square, sx, sy = _square(img)
    body = {
        "model": model,
        "temperature": 0,
        # 반복에 빠지면 일찍 끊는다 (정상 조각은 800토큰 안쪽)
        "max_tokens": 2048,
        "chat_template_kwargs": {"enable_thinking": False},
        "response_format": {"type": "json_schema", "json_schema": {"name": "labels", "schema": OCR_SCHEMA}},
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{base64.b64encode(square).decode()}"}},
                    {"type": "text", "text": _ocr_prompt(src_lang)},
                ],
            }
        ],
    }
    r = llm.post(body)
    content = r["choices"][0]["message"]["content"]
    try:
        raw = json.loads(content[content.find("[") : content.rfind("]") + 1])
    except ValueError:
        raw = [json.loads(m) for m in re.findall(r'\{[^{}]*"box_2d"[^{}]*\}', content)]
    labels = []
    for o in raw:
        text = " ".join(layout.clean(str(o.get("text", ""))).split())
        box = o.get("box_2d")
        if not text or not isinstance(box, list) or len(box) != 4:
            continue
        y1, x1, y2, x2 = (min(max(float(v), 0), 1000) / 1000 for v in box)
        x1, x2, y1, y2 = min(x1 * sx, 1), min(x2 * sx, 1), min(y1 * sy, 1), min(y2 * sy, 1)
        if x2 <= x1 or y2 <= y1:
            continue
        labels.append({"text": text, "box": [round(x1, 4), round(y1, 4), round(x2, 4), round(y2, 4)]})
    return labels


# 큰 이미지는 여백을 따라 조각으로 나눠 읽는다 (통째로는 작은 글자를 틀리거나 지어낸다)

TILE = 1024
MIN_GAP = 6
OVERLAP = 160
EDGE = 8
REPEAT = 3


def _uniform(hist: list[int], n: int) -> bool:
    """거의 모든 픽셀이 한 밝기면 빈 줄 (여백·구분선)."""
    acc = 0
    for med, c in enumerate(hist):
        acc += c
        if acc * 2 >= n:
            break
    near = sum(hist[max(0, med - 24) : med + 25])
    return n - near <= max(1, n * 0.003)


def _blank(gray: Image.Image, box, axis: int) -> list[bool]:
    """box 안의 줄마다 빈 줄인지. axis=0이면 가로줄(행), 1이면 세로줄(열)."""
    x0, y0, x1, y1 = box
    if axis == 0:
        return [_uniform(gray.crop((x0, y, x1, y + 1)).histogram(), x1 - x0) for y in range(y0, y1)]
    return [_uniform(gray.crop((x, y0, x + 1, y1)).histogram(), y1 - y0) for x in range(x0, x1)]


def _runs(flags: list[bool]) -> list[tuple[int, int]]:
    runs, start = [], None
    for i, f in enumerate(flags + [False]):
        if f and start is None:
            start = i
        elif not f and start is not None:
            runs.append((start, i))
            start = None
    return runs


def _cut(flags: list[bool], min_gap: int = MIN_GAP) -> int | None:
    """가운데에 가장 가까운, min_gap 이상 넓은 빈 줄의 중심. 없으면 None."""
    n, best = len(flags), None
    for a, b in _runs(flags):
        if a == 0 or b == n or b - a < min_gap:
            continue
        c = (a + b) // 2
        if best is None or min(c, n - c) > min(best, n - best):
            best = c
    return best


def _trim(gray: Image.Image, box, hard):
    """가장자리 여백을 잘라낸 (box, hard). 내용이 없으면 None."""
    x0, y0, x1, y1 = box
    rows = [i for i, b in enumerate(_blank(gray, box, 0)) if not b]
    if not rows:
        return None
    ny0, ny1 = y0 + rows[0], y0 + rows[-1] + 1
    cols = [i for i, b in enumerate(_blank(gray, (x0, ny0, x1, ny1), 1)) if not b]
    if not cols:
        return None
    nx0, nx1 = x0 + cols[0], x0 + cols[-1] + 1
    pad = 4
    nb = (max(x0, nx0 - pad), max(y0, ny0 - pad), min(x1, nx1 + pad), min(y1, ny1 + pad))
    nh = tuple(h and nb[i] == box[i] for i, h in enumerate(hard))
    return nb, nh


def _line_height(gray: Image.Image, box) -> int:
    """영역 안 글자 한 줄의 높이 추정: 내용이 있는 가로줄이 이어진 높이의 중앙값."""
    runs = sorted(b - a for a, b in _runs([not f for f in _blank(gray, box, 0)]) if b - a >= 3)
    return runs[len(runs) // 2] if runs else MIN_GAP


def _tiles(gray: Image.Image, box, hard=(False,) * 4, out=None) -> list:
    """[(box, hard)]. box=(x0, y0, x1, y1) 픽셀, hard=(왼, 위, 오른, 아래) 억지로 자른 경계인지."""
    out = [] if out is None else out
    trimmed = _trim(gray, box, hard)
    if trimmed is None:
        return out
    box, hard = trimmed
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    if w <= TILE and h <= TILE:
        out.append((box, hard))
        return out
    for axis in sorted((0, 1), key=lambda a: -(h if a == 0 else w)):
        c = _cut(_blank(gray, box, axis), MIN_GAP if axis == 0 else max(MIN_GAP, _line_height(gray, box)))
        if c is None:
            continue
        if axis == 0:
            _tiles(gray, (x0, y0, x1, y0 + c), hard[:3] + (False,), out)
            _tiles(gray, (x0, y0 + c, x1, y1), hard[:1] + (False,) + hard[2:], out)
        else:
            _tiles(gray, (x0, y0, x0 + c, y1), hard[:2] + (False,) + hard[3:], out)
            _tiles(gray, (x0 + c, y0, x1, y1), (False,) + hard[1:], out)
        return out
    if max(w, h) <= TILE * 1.5:
        out.append((box, hard))
        return out
    if h >= w:
        m = y0 + h // 2
        _tiles(gray, (x0, y0, x1, m + OVERLAP // 2), hard[:3] + (True,), out)
        _tiles(gray, (x0, m - OVERLAP // 2, x1, y1), hard[:1] + (True,) + hard[2:], out)
    else:
        m = x0 + w // 2
        _tiles(gray, (x0, y0, m + OVERLAP // 2, y1), hard[:2] + (True,) + hard[3:], out)
        _tiles(gray, (m - OVERLAP // 2, y0, x1, y1), (True,) + hard[1:], out)
    return out


def _dedupe(labels: list[dict]) -> list[dict]:
    """겹치게 자른 곳에서 두 조각이 같은 글자를 읽었으면 큰 쪽만 남긴다."""
    def area(b):
        return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])

    kept = []
    for lb in sorted(labels, key=lambda lb: -area(lb["box"])):
        b = lb["box"]
        dup = False
        for k in kept:
            if k["tile"] == lb["tile"]:
                continue
            kb = k["box"]
            inter = area([max(b[0], kb[0]), max(b[1], kb[1]), min(b[2], kb[2]), min(b[3], kb[3])])
            if inter > 0.6 * area(b):
                dup = True
                break
        if not dup:
            kept.append(lb)
    kept.sort(key=lambda lb: lb["order"])
    return kept


def _drop_repeats(labels: list[dict]) -> list[dict]:
    """글자가 빽빽하거나 사진이 있으면 12b가 같은 글자를 되풀이해 지어낸다. 그런 글자는 통째로 버린다."""
    count = Counter((lb.get("tile", 0), lb["text"]) for lb in labels)
    return [lb for lb in labels if count[(lb.get("tile", 0), lb["text"])] < REPEAT]


def _read_vlm(model: str, img: Image.Image, on_progress, src_lang: str = "auto", paragraphs: bool = False) -> list[dict]:
    W, H = img.size
    if W <= TILE and H <= TILE:
        on_progress("reading", 0, 1)
        return layout.group_blocks(_drop_repeats(extract(model, img, src_lang)), W, H, paragraphs=paragraphs)
    tiles = _tiles(img.convert("L"), (0, 0, W, H))
    labels = []
    for t, ((x0, y0, x1, y1), hard) in enumerate(tiles):
        on_progress("reading", t, len(tiles))
        tw, th = x1 - x0, y1 - y0
        for lb in extract(model, img.crop((x0, y0, x1, y1)), src_lang):
            bx1, by1, bx2, by2 = lb["box"][0] * tw, lb["box"][1] * th, lb["box"][2] * tw, lb["box"][3] * th
            if (hard[0] and bx1 < EDGE) or (hard[1] and by1 < EDGE) or (hard[2] and bx2 > tw - EDGE) or (hard[3] and by2 > th - EDGE):
                continue
            box = [round((x0 + bx1) / W, 4), round((y0 + by1) / H, 4), round((x0 + bx2) / W, 4), round((y0 + by2) / H, 4)]
            labels.append({"text": lb["text"], "box": box, "tile": t, "order": len(labels)})
    labels = _dedupe(_drop_repeats(labels))
    return layout.group_blocks([{"text": lb["text"], "box": lb["box"]} for lb in labels], W, H, paragraphs=paragraphs)


def resolve_vlm_model(model: str, models: list[dict] | None = None, allow_auto_pick: bool = False) -> str | None:
    """VLM OCR에 사용할 모델 ID를 고른다. 사용할 수 있는 비전 모델이 없으면 None."""
    fallback = config.settings.get("ocr_fallback_model", "")
    if fallback:
        return fallback
    if models is None:
        try:
            models = llm.list_models()
        except Exception:  # noqa: BLE001
            models = []
    by_id = {m["id"]: m for m in models}
    if model in by_id and by_id[model]["vision"] is False:
        return llm.pick_vision_model(models) if allow_auto_pick else None
    return model


def read_image(
    model: str,
    data: bytes,
    on_progress,
    src_lang: str = "auto",
    paragraphs: bool = False,
    return_engine: bool = False,
):
    """이미지 전체의 라벨 [{text, box, lines}]을 읽는다. ocr_url이 있으면 OCR 서버를 쓰고, 미지원 언어·저신뢰 auto는 VLM으로 넘긴다."""
    img = Image.open(io.BytesIO(data)).convert("RGB")
    W, H = img.size
    ocr_url = config.settings.get("ocr_url", "")

    def finish(blocks: list[dict], engine: str):
        return (blocks, engine) if return_engine else blocks

    if not ocr_url:
        vlm = resolve_vlm_model(model) or model
        return finish(_read_vlm(vlm, img, on_progress, src_lang, paragraphs), "vlm")

    info = probe_ocr(ocr_url)
    supported = ocr_supports_lang(src_lang, info if info.get("ok") else None)

    if not supported:
        vlm = resolve_vlm_model(model, allow_auto_pick=True)
        if not vlm:
            raise PeparError(
                f"원문 언어({llm.lang_name(src_lang)})는 현재 OCR 서버에서 지원하지 않아 비전 모델이 필요합니다. "
                "설정에서 VLM 폴백 모델을 지정하거나 비전 모델을 선택해 주세요."
            )
        return finish(_read_vlm(vlm, img, on_progress, src_lang, paragraphs), f"vlm:{vlm} (미지원 언어)")

    on_progress("reading", 0, 1)
    raw_lines, avg_score = extract_via_api(data, W, H, src_lang, ocr_url)

    # auto 모드에서 글자를 못 찾았거나 신뢰도가 낮으면(미지원 문자 등) VLM 폴백 시도
    low_conf = (not raw_lines) or (avg_score is not None and avg_score < AUTO_FALLBACK_SCORE)
    if src_lang == llm.DEFAULT_SRC_LANG and low_conf:
        vlm = resolve_vlm_model(model, allow_auto_pick=True)
        if vlm:
            print(
                f"[pepar] OCR 결과 불확실(줄 {len(raw_lines)}개, 신뢰도 {avg_score}), VLM({vlm})으로 폴백",
                file=sys.stderr,
                flush=True,
            )
            try:
                vlm_blocks = _read_vlm(vlm, img, on_progress, src_lang, paragraphs)
                if vlm_blocks:
                    return finish(vlm_blocks, f"vlm:{vlm} (자동 전환)")
            except Cancelled:
                raise
            except Exception as e:  # noqa: BLE001
                print(f"[pepar] VLM 폴백 실패, OCR 결과 사용: {type(e).__name__}: {e}", file=sys.stderr, flush=True)

    merged_lines = layout.merge_horizontal(raw_lines, W, H)
    blocks = layout.group_blocks(merged_lines, W, H, paragraphs=paragraphs)
    engine_label = info.get("engine") or "ocr"
    return finish(blocks, engine_label)


def run(
    model: str,
    data: bytes,
    on_progress,
    checkpoint=None,
    lang: str = "ko",
    src_lang: str = "auto",
) -> tuple[list[dict], int, str]:
    """(라벨 목록, 실패 라벨 수, 사용한 OCR 엔진). checkpoint에 OCR 결과와 번역문을 저장한다."""
    saved = {}
    if checkpoint and checkpoint.exists():
        try:
            saved = json.loads(checkpoint.read_text(encoding="utf-8"))
        except ValueError:
            saved = {}
    labels = saved.get("labels")
    engine = saved.get("ocr_engine", "")
    if labels is None:
        labels, engine = read_image(model, data, on_progress, src_lang=src_lang, return_engine=True)
        saved = {"labels": labels, "ocr_engine": engine}
        if checkpoint:
            checkpoint.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
    if not labels:
        raise PeparError("이미지에서 글자를 찾지 못했습니다.")

    def save():
        if checkpoint:
            checkpoint.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")

    failed = translate_labels(model, labels, on_progress, lang, "image", save, src_lang=src_lang)
    return labels, failed, engine


def translate_labels(
    model: str,
    labels: list[dict],
    on_progress,
    lang: str,
    kind: str,
    save=lambda: None,
    src_lang: str = "auto",
) -> int:
    """라벨마다 번역문을 "ko" 키에 채우고, 실패한 라벨 수를 돌려준다."""
    # src: 수식 자리를 <x0/>로 바꾼 글, keep: 수식뿐인 문단 (번역하지 않는다)
    def need(lb):
        if lb.get("keep"):
            return False
        if layout.is_equation_block(lb["text"], lb.get("src", ""), lb.get("lines", 1)):
            lb["keep"] = True
            return False
        return llm.worth(llm.TOKEN.sub("", lb.get("src", lb["text"])), lang)

    todo = [i for i, lb in enumerate(labels) if "ko" not in lb and need(lb)]
    items = [{"text": lb.get("src", lb["text"])} for lb in labels]
    context = "\n".join(lb["text"] for lb in labels)[:3000]
    system = llm.system_prompt(context, kind, lang, src_lang=src_lang)
    total = sum(1 for lb in labels if need(lb))
    done = total - len(todo)
    on_progress("translating", done, total)
    for idxs in llm.batches([items[i] for i in todo]):
        real = [todo[k] for k in idxs]
        for i, t in llm.translate_batch(model, system, items, real).items():
            labels[i]["ko"] = layout.clean(t)
        save()
        done += len(real)
        on_progress("translating", done, total)
    return sum(1 for lb in labels if "ko" not in lb and need(lb))
