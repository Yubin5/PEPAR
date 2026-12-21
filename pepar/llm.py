"""로컬 LLM(llama.cpp OpenAI 호환 API) 클라이언트, 언어·프롬프트 규칙, 배치 번역."""

import hashlib
import json
import re
import sys
import time
from collections import Counter

import requests

import config
from errors import Cancelled, LLMUnavailable, PeparError

BATCH_CHARS = 2500
BATCH_ITEMS = 12

# LLM에 보내는 자리표시: <x3/> 보존할 요소, <t3>…</t3> 링크·강조
TOKEN = re.compile(r"<(/?)([tx])(\d+)\s*/?>")
OLD_TOKEN = re.compile(r"⟦(/?)(\d+)⟧")

LANGS = {
    "ko": ("한국어", "Korean"),
    "en": ("English", "English"),
    "ja": ("日本語", "Japanese"),
    "zh": ("中文(简体)", "Simplified Chinese"),
    "es": ("Español", "Spanish"),
    "fr": ("Français", "French"),
    "de": ("Deutsch", "German"),
}
DEFAULT_LANG = "ko"
DEFAULT_SRC_LANG = "auto"

CUSTOM_LANGS: dict[str, str] = {}
CUSTOM_RE = re.compile(r"^x-[0-9a-f]{8}$")
CUSTOM_MAX = 40


def custom_code(text: str) -> str:
    """같은 표현이면 대소문자·띄어쓰기가 달라도 같은 코드."""
    norm = " ".join(text.lower().split())
    return "x-" + hashlib.sha256(norm.encode()).hexdigest()[:8]


def clean_custom(text: str) -> str:
    """직접 입력한 언어 이름. 제어 문자와 줄바꿈을 없애고 길이를 자른다. 비면 PeparError."""
    text = " ".join("".join(c for c in text if c.isprintable()).split())[:CUSTOM_MAX]
    if not text:
        raise PeparError("번역할 언어를 입력해 주세요.")
    return text


def is_lang(code: str) -> bool:
    return code in LANGS or code in CUSTOM_LANGS


def is_src_lang(code: str) -> bool:
    return code == DEFAULT_SRC_LANG or is_lang(code)


def lang_name(code: str) -> str:
    """화면에 보일 이름."""
    if code == DEFAULT_SRC_LANG:
        return "자동 감지"
    if code in LANGS:
        return LANGS[code][0]
    return CUSTOM_LANGS.get(code, code)


def lang_prompt_label(code: str) -> str:
    """프롬프트에 넣을 언어 표현."""
    if code in LANGS:
        return LANGS[code][1]
    return f'"{CUSTOM_LANGS.get(code, code)}"'


# 번역할 글자가 있는지: 번역할 언어의 문자가 아닌 글자가 2자 이상 (일본어는 가나만 자기 문자)
KANA = "\u3040-\u30ff"
HANZI = "\u3400-\u9fff"
_OWN_SCRIPT = {"ko": "가-힣ㄱ-ㅎㅏ-ㅣ", "ja": KANA, "zh": HANZI}
_WORTH = {lang: re.compile(rf"[^\W\d_{_OWN_SCRIPT.get(lang, '')}]") for lang in LANGS}
_WORTH_ANY = re.compile(r"[^\W\d_]")
_WORTH_JA_TEXT = re.compile(rf"[^\W\d_{KANA}{HANZI}]")
_HAS_KANA = re.compile(rf"[{KANA}]")


def worth(text: str, lang: str = "ko") -> bool:
    pat = _WORTH_JA_TEXT if lang == "ja" and _HAS_KANA.search(text) else _WORTH.get(lang, _WORTH_ANY)
    return len(pat.findall(text)) >= 2


def batches(items):
    cur, size = [], 0
    for i, it in enumerate(items):
        if cur and (size + len(it["text"]) > BATCH_CHARS or len(cur) >= BATCH_ITEMS):
            yield cur
            cur, size = [], 0
        cur.append(i)
        size += len(it["text"])
    if cur:
        yield cur


SYSTEM = """You are a professional translator{from_clause} into {lang}.

Document context (use it for consistent terminology only; do not translate it):
{context}

Rules:
1. Translate each item's "text"{from_clause} into natural {lang}. {style}
2. Self-closing tags like <x0/>, <x1/> stand for formulas, citations, code, images or other elements that must be kept. Copy every such tag exactly once and unchanged, placed where it fits {lang} grammar.
3. A tag pair <t0>...</t0> marks a link or emphasis. Keep both tags and put them around the {lang} words that correspond to the original span.
4. Never add, drop or renumber tags.
5. Keep product/model/method names, acronyms, dataset and metric names, code identifiers, and mathematical formulas/variables (e.g., N = 6, O(n²), d_k, L = L_s + λL_c) in their original form. Never translate equations. A technical term may be translated with the original in parentheses the first time it appears in an item.
6. If an item is already in {lang}, return it unchanged.
7. Output ONLY a JSON array of objects {{"id": <same id>, "text": "<{lang}>"}} covering every input id. No commentary."""

STYLE = {
    "ko": {
        "pdf": "This is a PDF document (often a paper or report). Each item is a paragraph, heading or label drawn over the "
        "original in its box: use the written plain style (~한다, ~이다) for prose and translate headings and labels concisely.",
        "arxiv": "This is an academic paper: use the written plain style (~한다, ~이다), not 합니다체.",
        "web": "Use the written plain style (~한다, ~이다) for prose; translate short UI labels and headings concisely.",
    },
    "ja": {
        "arxiv": "This is an academic paper: use the written plain style (である調), not です・ます調.",
    },
    "*": {
        "pdf": "This is a PDF document (often a paper or report). Each item is a paragraph, heading or label drawn over the "
        "original in its box: use a formal written register for prose and translate headings and labels concisely.",
        "text": "This is plain text pasted by the user. Keep its tone and register (formal or casual, polite or plain) "
        "and keep list markers and numbering.",
        "arxiv": "This is an academic paper: use a formal academic register.",
        "web": "Use natural written prose; translate short UI labels and headings concisely.",
    },
}

IMAGE_EXAMPLES = {
    "ko": "'hidden state' → '은닉 상태', 'Input Encoder' → '입력 인코더'",
    "ja": "'hidden state' → '隠れ状態', 'Input Encoder' → '入力エンコーダ'",
    "zh": "'hidden state' → '隐藏状态', 'Input Encoder' → '输入编码器'",
}

IMAGE_STYLE = (
    "These are text labels read from an image (a diagram, figure, screenshot, sign or photo). Each translated label is "
    "drawn over the original in the same box, so keep it about as short as the original; use noun phrases for labels. "
    "Unlike rule 5, translate common technical terms{examples} and do not add the original in parentheses; "
    "keep only proper names, acronyms, symbols and code as they are."
)


def system_prompt(context: str, kind: str, lang: str = "ko", src_lang: str = "auto") -> str:
    if kind == "image":
        ex = IMAGE_EXAMPLES.get(lang)
        style = IMAGE_STYLE.format(examples=f" (e.g. {ex})" if ex else "")
    else:
        style_kind = "web" if kind == "html" else kind
        style = STYLE.get(lang, {}).get(style_kind) or STYLE["*"][style_kind]

    from_clause = ""
    if src_lang and src_lang != DEFAULT_SRC_LANG:
        from_clause = f" from {lang_prompt_label(src_lang)}"
        if src_lang not in LANGS:
            src_text = CUSTOM_LANGS.get(src_lang, src_lang)
            style = f'The source language was specified by the user as "{src_text}". {style}'

    if lang in LANGS:
        return SYSTEM.format(lang=LANGS[lang][1], from_clause=from_clause, context=context, style=style)
    target = CUSTOM_LANGS[lang]
    style = (
        f'The target language was typed by the user as free text: "{target}". Interpret it as a language, dialect, '
        f"script or register and write every translation in it. {style}"
    )
    return SYSTEM.format(lang=f'"{target}"', from_clause=from_clause, context=context, style=style)


def describe_request_error(e: Exception) -> str:
    print(f"[pepar] 요청 실패: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
    if isinstance(e, requests.exceptions.Timeout):
        return "응답 시간이 초과되었습니다."
    if isinstance(e, requests.exceptions.SSLError):
        return "보안 연결(SSL)에 실패했습니다."
    if isinstance(e, requests.exceptions.TooManyRedirects):
        return "리다이렉트가 너무 많습니다."
    if isinstance(e, (requests.exceptions.InvalidURL, requests.exceptions.InvalidSchema, requests.exceptions.MissingSchema)):
        return "주소 형식이 올바르지 않습니다."
    if isinstance(e, requests.exceptions.ConnectionError):
        return "서버에 연결할 수 없습니다. 주소가 맞는지, 사이트가 열려 있는지 확인해 주세요."
    return "요청에 실패했습니다."


def list_models(llm_url: str | None = None) -> list[dict]:
    """[{id, loaded, vision}]. vision은 모르면 None (llama-server 실행 방식마다 대답 형식이 다르다)."""
    url = config.llm_models_url(llm_url or config.settings["llm_url"])
    r = requests.get(url, timeout=5)
    r.raise_for_status()
    body = r.json()
    caps = {
        x.get("name") or x.get("model"): x["capabilities"]
        for x in body.get("models") or []
        if isinstance(x, dict) and isinstance(x.get("capabilities"), list)
    }
    out = []
    for m in body.get("data", []):
        if m.get("id") == "default":
            continue
        modalities = (m.get("architecture") or {}).get("input_modalities")
        if modalities is not None:
            vision = "image" in modalities
        elif m["id"] in caps:
            vision = "multimodal" in caps[m["id"]]
        else:
            vision = None
        status = m.get("status")
        out.append(
            {
                "id": m["id"],
                "loaded": status is None or status.get("value") in ("loaded", "sleeping"),
                "vision": vision,
            }
        )
    return out


def pick_default_model(models: list[dict]) -> str:
    for m in models:
        if m["loaded"]:
            return m["id"]
    return models[0]["id"] if models else ""


def pick_vision_model(models: list[dict], preferred: str = "") -> str:
    """비전(이미지)을 지원하는 모델을 고른다. preferred가 있으면 우선한다."""
    if preferred:
        return preferred
    for m in models:
        if m.get("vision") and m.get("loaded"):
            return m["id"]
    for m in models:
        if m.get("vision"):
            return m["id"]
    return ""


should_stop = lambda: False  # noqa: E731


def post(body: dict, attempts: int = 8, wait: int = 20, stop=None, llm_url: str | None = None) -> dict:
    """LLM에 보낸다. 서버가 안 되면 기다렸다 다시 하고, 기다리는 동안에도 취소를 본다."""
    check_stop = stop or should_stop
    endpoint = config.llm_endpoint(llm_url) if llm_url else config.settings["llm_url"]
    last = detail = ""
    for n in range(attempts):
        if check_stop():
            raise Cancelled
        try:
            r = requests.post(endpoint, json=body, timeout=900)
            if r.status_code < 500:
                r.raise_for_status()
                return r.json()
            last = f"HTTP {r.status_code}: {r.text[:200]}"
            detail = f"HTTP {r.status_code}"
        except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError) as e:
            # 응답이 중간에 끊긴 것(LLM 서버가 죽었다 다시 뜰 때)도 다시 시도
            last = f"{type(e).__name__}: {e}"
            detail = (
                "응답 시간 초과"
                if isinstance(e, requests.Timeout)
                else "응답이 중간에 끊김"
                if isinstance(e, requests.exceptions.ChunkedEncodingError)
                else "연결 실패"
            )
        print(f"[pepar] LLM 서버 응답 없음 ({n + 1}/{attempts}), {wait}초 후 재시도: {last}", file=sys.stderr, flush=True)
        until = time.time() + wait
        while time.time() < until:
            if check_stop():
                raise Cancelled
            time.sleep(min(0.5, max(0, until - time.time())))
    raise LLMUnavailable(
        f"LLM 서버({endpoint})가 응답하지 않습니다 ({detail}). 서버가 실행 중인지 확인한 뒤 다시 시도해 주세요. 이미 번역한 부분은 이어서 진행됩니다."
    )


# 스키마로 강제해 JSON이 깨지지 않게
RESPONSE_SCHEMA = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {"id": {"type": "integer"}, "text": {"type": "string"}},
        "required": ["id", "text"],
    },
}


def _call(model: str, system: str, payload: list[dict], temperature: float = 0.2) -> list[dict]:
    body = {
        "model": model,
        "temperature": temperature,
        "response_format": {"type": "json_schema", "json_schema": {"name": "translations", "schema": RESPONSE_SCHEMA}},
        "max_tokens": 8192,
        "chat_template_kwargs": {"enable_thinking": False},
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
    }
    content = post(body)["choices"][0]["message"]["content"]
    i, j = content.find("["), content.rfind("]")
    if i < 0 or j < i:
        raise ValueError("JSON 배열 없음")
    return json.loads(content[i : j + 1])


def _tokens(s: str, pairs: bool = True) -> Counter:
    return Counter(f"{m.group(1)}{m.group(2)}{m.group(3)}" for m in TOKEN.finditer(s) if pairs or m.group(2) == "x")


def _valid(src_text: str, translated, pairs: bool = True) -> bool:
    if not isinstance(translated, str) or not translated.strip():
        return False
    return _tokens(translated, pairs) == _tokens(src_text, pairs)


def _strip_pairs(s: str) -> str:
    return TOKEN.sub(lambda m: m.group(0) if m.group(2) == "x" else "", s)


def _one(model: str, system: str, text: str, temperature: float) -> str | None:
    result = _call(model, system, [{"id": 0, "text": text}], temperature)
    return result[0].get("text") if result and isinstance(result[0], dict) else None


def translate_batch(model: str, system: str, items: list[dict], idxs: list[int]) -> dict[int, str]:
    """{항목 index: 번역문}. 실패한 항목은 빠진다."""
    out = {}
    try:
        result = _call(model, system, [{"id": k, "text": items[i]["text"]} for k, i in enumerate(idxs)])
        by_id = {r.get("id"): r.get("text") for r in result if isinstance(r, dict)}
        for k, i in enumerate(idxs):
            if _valid(items[i]["text"], by_id.get(k)):
                out[i] = by_id[k]
    except (requests.HTTPError, ValueError, KeyError) as e:
        print(f"[pepar] 배치 실패, 항목별로 재시도: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
    # 실패한 항목은 하나씩: 같은 온도 → 높은 온도 → 링크·강조 태그를 빼고
    for i in idxs:
        if i in out:
            continue
        text = items[i]["text"]
        attempts = [(text, 0.2, True), (text, 0.7, True)]
        if len(idxs) == 1:
            attempts = attempts[1:]
        if _strip_pairs(text) != text:
            attempts.append((_strip_pairs(text), 0.2, False))
        for src_text, temp, pairs in attempts:
            try:
                t = _one(model, system, src_text, temp)
            except (requests.HTTPError, ValueError, KeyError, IndexError) as e:
                print(f"[pepar] 항목 {i} 재시도 오류: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
                continue
            if _valid(src_text, t, pairs):
                out[i] = t
                if not pairs:
                    print(f"[pepar] 항목 {i}: 링크·강조 표시를 빼고 번역함", file=sys.stderr, flush=True)
                break
        else:
            print(f"[pepar] 항목 {i} 번역 실패, 원문 유지: {text[:80]!r}", file=sys.stderr, flush=True)
    return out
