"""공통 텍스트 정리 및 줄→문단 레이아웃 병합 유틸 (OCR·PDF 공용)."""

import re

SURROGATE = re.compile(r"[\ud800-\udfff]")
CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7a3]")
# 글머리 기호·번호 목록·참고문헌 번호([1], 12., (1), (a), • 등 — (SAM) 같은 대문자 약어 제외)
LIST_MARKER = re.compile(r"^(?:[•▪◦‣\-–—*]|\[[0-9]{1,3}\]|\((?:\d{1,2}|[a-z]|i{1,3}|iv|v)\)|[0-9]{1,3}\.)\s+")

_TAG_RE = re.compile(r"<x\d+/>")
_EQ_OP = re.compile(r"[=≈≤≥≠≡∈∉⊂⊆∪∩∝∑∏∫∂∇√±×·÷→←↔↦⊙⊕⊗∞−]")
_BIG_O = re.compile(r"^[OΘΩ]\s*\([^)]{1,40}\)$")
_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_MATH_FUNCS = {
    "sin", "cos", "tan", "cot", "sec", "csc", "sinh", "cosh", "tanh", "arcsin", "arccos", "arctan",
    "log", "ln", "lg", "exp", "sqrt", "abs", "min", "max", "argmin", "argmax", "arg", "lim", "sup", "inf",
    "det", "dim", "rank", "tr", "diag", "sign", "sgn", "mod", "gcd", "lcm", "Pr", "var", "cov", "std", "mean",
    "softmax", "sigmoid", "relu", "gelu", "silu", "swish", "elu", "concat", "norm", "layernorm", "batchnorm",
    "attention", "multihead", "ffn", "pos", "lrate", "head", "dropout", "loss", "bce", "mse", "iou", "dice",
    "conv", "mlp", "pool", "avg", "sum", "prod", "kl", "ce", "gt", "pe", "ff", "model",
}


_COMMON_TWO = {
    "am", "an", "as", "at", "be", "by", "do", "go", "he", "if", "in",
    "is", "it", "me", "my", "no", "of", "on", "or", "so", "to", "up", "us", "we",
}


def is_equation_block(text: str, src: str = "", lines: int = 1) -> bool:
    """단독 수식 블록인지 판별한다 (본문 문장 속 인라인 수식은 False)."""
    check = src or text
    no_tags = _TAG_RE.sub(" ", check).strip()
    if src and "<x" in src and len(re.findall(r"[^\W\d_]", no_tags)) < 2:
        return True
    if lines > 2 or len(text) > 160 or CJK.search(no_tags):
        return False
    stripped = text.strip().rstrip(".,;")
    if _BIG_O.match(stripped):
        return True
    if not _EQ_OP.search(text) and "<x" not in src:
        return False
    prose_words = []
    for w in _WORD_RE.findall(no_tags):
        if len(w) <= 1 or "_" in w or any(ch.isdigit() for ch in w):
            continue
        if len(w) == 2 and w not in _COMMON_TWO:
            continue
        if w.isupper() or (any(ch.isupper() for ch in w[1:]) and any(ch.islower() for ch in w)):
            continue
        if w.lower() in _MATH_FUNCS:
            continue
        prose_words.append(w)
    if not prose_words:
        return bool(_EQ_OP.search(text) or "<x" in src)
    return False


def clean(s: str) -> str:
    """모델이나 PDF가 짝 없는 서로게이트를 내면 UTF-8 저장이 터지므로 지운다."""
    return SURROGATE.sub("", s)


def join_text(a: str, b: str) -> str:
    """두 줄을 잇는다. 영문 하이픈 줄바꿈은 붙이고, CJK 글자 사이는 띄어쓰기를 넣지 않는다."""
    if a.endswith("-") and b[:1].islower():
        return a[:-1] + b
    return a + ("" if CJK.match(a[-1:]) and CJK.match(b[:1]) else " ") + b


def merge_horizontal(labels: list[dict], W: int, H: int, gap_factor: float = 1.1) -> list[dict]:
    """같은 가로줄에 바로 옆으로 나뉜 OCR 조각을 하나의 줄로 잇는다."""
    if len(labels) < 2:
        return list(labels)

    items = []
    for lb in labels:
        x1, y1, x2, y2 = lb["box"][0] * W, lb["box"][1] * H, lb["box"][2] * W, lb["box"][3] * H
        items.append({"lb": lb, "x1": x1, "y1": y1, "x2": x2, "y2": y2, "h": max(1.0, y2 - y1)})

    items.sort(key=lambda it: (it["y1"], it["x1"]))
    merged: list[dict] = []
    for it in sorted(items, key=lambda it: it["x1"]):
        best = None
        for m in merged:
            min_h = min(m["h"], it["h"])
            max_h = max(m["h"], it["h"])
            # 영문 소문자만 있는 짧은 단어("of", "in")는 대문자+하강선("Synergy-Guided")의 ~0.55배 높이라 2.2배까지 허용
            if max_h / min_h > 2.2:
                continue
            overlap = min(m["y2"], it["y2"]) - max(m["y1"], it["y1"])
            if overlap < 0.55 * min_h:
                continue
            gap = it["x1"] - m["x2"]
            if -0.35 * max_h <= gap <= gap_factor * max_h:
                if best is None or gap < best[0]:
                    best = (gap, m)
        if best is None:
            merged.append(
                {
                    "text": it["lb"]["text"],
                    "x1": it["x1"],
                    "y1": it["y1"],
                    "x2": it["x2"],
                    "y2": it["y2"],
                    "h": it["h"],
                }
            )
            continue
        m = best[1]
        m["text"] = join_text(m["text"], it["lb"]["text"])
        m["x1"] = min(m["x1"], it["x1"])
        m["y1"] = min(m["y1"], it["y1"])
        m["x2"] = max(m["x2"], it["x2"])
        m["y2"] = max(m["y2"], it["y2"])
        m["h"] = max(m["h"], it["h"])

    merged.sort(key=lambda m: (m["y1"], m["x1"]))
    return [
        {
            "text": m["text"],
            "box": [
                round(max(0.0, m["x1"] / W), 4),
                round(max(0.0, m["y1"] / H), 4),
                round(min(1.0, m["x2"] / W), 4),
                round(min(1.0, m["y2"] / H), 4),
            ],
        }
        for m in merged
    ]


def _estimate_line_gap(items: list[dict]) -> float | None:
    """페이지 내 같은 크기·같은 열의 연속된 줄 사이 정상 줄 간격(중앙값)을 추정한다."""
    gaps = []
    for i, a in enumerate(items):
        for j in range(i + 1, min(len(items), i + 8)):
            b = items[j]
            dy = b["y1"] - a["y2"]
            if dy < 0:
                continue
            ref = max(a["fs"], b["fs"])
            if dy > 1.2 * ref:
                break
            if not (0.85 <= b["fs"] / a["fs"] <= 1.18):
                continue
            if min(a["x2"], b["x2"]) <= max(a["x1"], b["x1"]):
                continue
            if abs(a["x1"] - b["x1"]) < 0.5 * ref and (a["x2"] - a["x1"]) > 5 * ref:
                gaps.append(dy)
                break
    if len(gaps) < 3:
        return None
    gaps.sort()
    return gaps[len(gaps) // 2]


def _row_sibling_counts(items: list[dict]) -> list[int]:
    """각 줄과 같은 세로 높이(같은 행)에 나란히 놓인 다른 줄 개수를 센다 (표/다단 감지용)."""
    counts = [0] * len(items)
    for i, a in enumerate(items):
        for j in range(i + 1, len(items)):
            b = items[j]
            if b["y1"] >= a["y2"]:
                break
            ov = min(a["y2"], b["y2"]) - max(a["y1"], b["y1"])
            if ov >= 0.45 * min(a["h"], b["h"]):
                counts[i] += 1
                counts[j] += 1
    return counts


def _is_centered(x1: float, x2: float, bx1: float, bx2: float, ref: float) -> bool:
    """양쪽 여백이 비슷하게 안으로 들어와 가운데 정렬로 보이는지 (들여쓴 좌측 정렬 문단 제외)."""
    mid = (x1 + x2) / 2
    bmid = (bx1 + bx2) / 2
    if abs(mid - bmid) >= 0.5 * ref:
        return False
    # 한쪽 끝만 맞고 다른 쪽만 들여쓴 경우(오른쪽 끝 정렬된 들여쓰기 줄)는 가운데 정렬이 아니다
    left_diff = abs(x1 - bx1)
    right_diff = abs(x2 - bx2)
    if left_diff > 0.5 * ref and right_diff < 0.35 * ref:
        return False
    if right_diff > 0.5 * ref and left_diff < 0.35 * ref:
        return False
    return True


def _order_columns(blocks: list[dict]) -> list[dict]:
    """2단 논문처럼 좌·우 열이 뚜렷하게 나뉘면 왼쪽 열을 먼저 읽고 오른쪽 열을 읽는 순서로 정렬한다."""
    if len(blocks) < 4:
        return blocks
    # 0.42~0.58 사이에서 블록이 거의 가로지르지 않는 세로 여백(gutter) 탐색
    best_x, best_cross = None, len(blocks)
    for step in range(42, 59):
        gx = step / 100.0
        left = [b for b in blocks if b["box"][2] <= gx]
        right = [b for b in blocks if b["box"][0] >= gx]
        cross = [b for b in blocks if b["box"][0] < gx < b["box"][2]]
        if len(left) >= 2 and len(right) >= 2:
            # 양쪽 모두 표 셀·수식 번호가 아닌 실제 본문 열(폭 30% 이상, 2줄 이상)을 포함해야 2단 레이아웃
            has_left_col = any((b["box"][2] - b["box"][0]) >= 0.30 and b.get("lines", 1) >= 2 for b in left)
            has_right_col = any((b["box"][2] - b["box"][0]) >= 0.30 and b.get("lines", 1) >= 2 for b in right)
            if not (has_left_col and has_right_col):
                continue
            # 좌·우 열의 세로 범위가 실제로 겹쳐야 2단 레이아웃
            ly1, ly2 = min(b["box"][1] for b in left), max(b["box"][3] for b in left)
            ry1, ry2 = min(b["box"][1] for b in right), max(b["box"][3] for b in right)
            if min(ly2, ry2) - max(ly1, ry1) > 0.15 and len(cross) < best_cross:
                best_cross, best_x = len(cross), gx
    if best_x is None:
        return blocks
    # 세로 구간을 전폭(Span) 블록 기준으로 나눠, 각 2단 구간마다 왼쪽 열 → 오른쪽 열 순으로 배치
    spans = sorted([b for b in blocks if b["box"][0] < best_x < b["box"][2]], key=lambda b: b["box"][1])
    cols = [b for b in blocks if not (b["box"][0] < best_x < b["box"][2])]
    out = []
    cur_top = -1.0
    for sp in spans + [None]:
        limit = sp["box"][1] if sp is not None else 2.0
        band = [b for b in cols if cur_top <= b["box"][1] < limit]
        left = sorted([b for b in band if b["box"][2] <= best_x], key=lambda b: (b["box"][1], b["box"][0]))
        right = sorted([b for b in band if b["box"][0] >= best_x], key=lambda b: (b["box"][1], b["box"][0]))
        out.extend(left)
        out.extend(right)
        if sp is not None:
            out.append(sp)
            cur_top = sp["box"][1]
    return out


def group_blocks(labels: list[dict], W: int, H: int, paragraphs: bool = False) -> list[dict]:
    """줄을 문단 블록으로 묶는다 (lines: 합친 줄 수). paragraphs=True는 PDF 본문용."""
    if not labels:
        return []

    items = []
    for lb in sorted(labels, key=lambda lb: (lb["box"][1], lb["box"][0])):
        x1, y1, x2, y2 = lb["box"][0] * W, lb["box"][1] * H, lb["box"][2] * W, lb["box"][3] * H
        h = max(1e-6, y2 - y1)
        has_size = lb.get("size") is not None and float(lb["size"]) > 0
        fs = float(lb["size"]) if has_size else h
        items.append(
            {
                "lb": lb,
                "x1": x1,
                "y1": y1,
                "x2": x2,
                "y2": y2,
                "h": h,
                "fs": fs,
                "has_size": has_size,
                "bold": bool(lb.get("bold")),
                "is_list": bool(LIST_MARKER.match(lb["text"])),
            }
        )

    siblings = _row_sibling_counts(items) if paragraphs else [0] * len(items)
    normal_gap = _estimate_line_gap(items) if paragraphs else None
    blocks = []

    for idx, it in enumerate(items):
        lb = it["lb"]
        x1, y1, x2, y2 = it["x1"], it["y1"], it["x2"], it["y2"]
        h, fs = it["h"], it["fs"]
        sib = siblings[idx]
        target = None

        for bl in reversed(blocks):
            lx1, ly1, lx2, ly2 = bl["last"]
            lh, lfs = bl["last_h"], bl["last_fs"]
            ref_fs = max(fs, lfs)

            if y1 <= ly1:
                continue
            gap = y1 - ly2
            if paragraphs and it["has_size"] and bl["has_size"]:
                if not (0.85 <= fs / lfs <= 1.18):
                    continue
                max_gap = 0.55 * ref_fs
                if normal_gap is not None:
                    max_gap = min(1.25 * ref_fs, max(0.45 * ref_fs, normal_gap * 1.55))
                if gap > max_gap or gap < -0.35 * ref_fs:
                    continue
            else:
                if not (gap < 0.6 * lh and 0.65 < h / lh < 1.55):
                    continue

            bx1, _, bx2, _ = (bl["box"][0] * W, bl["box"][1] * H, bl["box"][2] * W, bl["box"][3] * H)
            if min(x2, bx2) <= max(x1, bx1):
                continue

            if not paragraphs:
                left = abs(x1 - bx1) < 1.5 * lh
                aligned = left or abs((x1 + x2) / 2 - (bx1 + bx2) / 2) < 1.5 * lh
                if aligned:
                    target = bl
                    break
                continue

            col_narrow = (bx2 - bx1) < 0.30 * W and (x2 - x1) < 0.30 * W
            if col_narrow and bl["had_sib"] and sib > 0:
                continue

            if bl["lines"] == 1 and bl["bold"] and not it["bold"] and (lx2 - lx1) < 0.55 * (x2 - x1):
                break

            if it["is_list"]:
                break

            if bl["lines"] >= 2 and lx2 < bl["max_x2"] - 2.5 * ref_fs:
                break

            base_x1 = bl["body_x1"] if bl["body_x1"] is not None else bl["first_x1"]

            if x1 - base_x1 > 0.5 * ref_fs:
                # 목록·참고문헌 첫 줄 아래의 내어쓰기 이어짐
                if bl["lines"] == 1 and bl["is_list"] and (x1 - bl["first_x1"]) <= 4.0 * ref_fs:
                    target = bl
                    bl["pending_indent"] = ("hanging", x1)
                    break
                if bl["indent_kind"] == "none" and _is_centered(x1, x2, bx1, bx2, ref_fs):
                    target = bl
                    break
                break

            # 첫 줄 들여쓰기 문단의 둘째 줄
            if bl["lines"] == 1 and bl["first_x1"] - x1 > 0.5 * ref_fs:
                if (bl["first_x1"] - x1) <= 3.5 * ref_fs and not bl["is_list"]:
                    if lx2 >= x2 - 2.0 * ref_fs or lx2 > x1 + 0.55 * (bx2 - x1):
                        if not _is_centered(x1, x2, bx1, bx2, ref_fs):
                            target = bl
                            bl["pending_indent"] = ("first_line", x1)
                            break
                        target = bl
                        break
                continue

            if abs(x1 - base_x1) <= 0.6 * ref_fs:
                if bl["lines"] == 1 and lx2 < x2 - 4.0 * ref_fs and not bl["is_list"]:
                    break
                target = bl
                if bl["body_x1"] is None:
                    bl["pending_indent"] = ("none", x1)
                break

            if bl["indent_kind"] == "none" and _is_centered(x1, x2, bx1, bx2, ref_fs):
                target = bl
                break

        if target is None:
            blocks.append(
                {
                    "text": lb["text"],
                    "box": list(lb["box"]),
                    "lines": 1,
                    "last": (x1, y1, x2, y2),
                    "last_h": h,
                    "last_fs": fs,
                    "had_sib": sib > 0,
                    "has_size": it["has_size"],
                    "bold": it["bold"],
                    "is_list": it["is_list"],
                    "first_x1": x1,
                    "body_x1": None,
                    "max_x2": x2,
                    "indent_kind": "none",
                    "lefts": [x1],
                    "mids": [(x1 + x2) / 2],
                    "h": fs,
                }
            )
            continue

        b = target["box"]
        target["text"] = join_text(target["text"], lb["text"])
        target["box"] = [
            min(b[0], lb["box"][0]),
            min(b[1], lb["box"][1]),
            max(b[2], lb["box"][2]),
            max(b[3], lb["box"][3]),
        ]
        target["lines"] += 1
        target["last"] = (x1, y1, x2, y2)
        target["last_h"] = h
        target["last_fs"] = fs
        target["had_sib"] = target["had_sib"] or (sib > 0)
        target["max_x2"] = max(target["max_x2"], x2)
        if "pending_indent" in target:
            kind, bx = target.pop("pending_indent")
            target["indent_kind"] = kind
            target["body_x1"] = bx
        target["lefts"].append(x1)
        target["mids"].append((x1 + x2) / 2)

    for bl in blocks:
        spread = lambda v: max(v) - min(v)  # noqa: E731
        if (
            bl["lines"] > 1
            and bl["indent_kind"] == "none"
            and spread(bl["lefts"]) > 0.1 * bl["h"]
            and spread(bl["mids"]) < 0.5 * spread(bl["lefts"])
        ):
            bl["align"] = "center"

    result = [
        {k: v for k, v in bl.items() if k in ("text", "box", "lines", "align")}
        for bl in blocks
    ]
    return _order_columns(result) if paragraphs else result
