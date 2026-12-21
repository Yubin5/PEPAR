"""파일 캐시, 원본 저장소(이미지·텍스트·PDF), sources/langs 메타데이터 및 문서 검색·삭제."""

import html as htmllib
import json
import re
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

import config
import llm

CACHE: Path = config.settings["cache_dir"]
CACHE.mkdir(parents=True, exist_ok=True)
SOURCES = CACHE / "sources.json"
IMAGES = CACHE / "images"
IMAGES.mkdir(exist_ok=True)
TEXTS = CACHE / "texts"
TEXTS.mkdir(exist_ok=True)
PDFS = CACHE / "pdfs"
PDFS.mkdir(exist_ok=True)
HTMLS = CACHE / "htmls"
HTMLS.mkdir(exist_ok=True)
STORES = (IMAGES, TEXTS, PDFS, HTMLS)
CUSTOM_LANGS = CACHE / "langs.json"

KEY_RE = re.compile(r"^(\d{4}\.\d{4,5}(v\d+)?|[witph]-[0-9a-f]{12})$")  # w-웹, i-이미지, t-텍스트, p-PDF, h-HTML 파일
# 모델 칸: 한국어는 모델 이름, 다른 언어는 모델@언어, 직접 입력한 언어는 모델@x-<해시>
MODEL_RE = re.compile(r"^[\w.\-]+(@([a-z]{2}|x-[0-9a-f]{8}))?$")

sources_lock = threading.Lock()
_text_cache: dict[str, tuple[float, str]] = {}


@dataclass
class Source:
    kind: str  # "arxiv" | "web" | "image" | "text" | "pdf" | "html"
    key: str
    url: str


def load_sources() -> dict:
    try:
        return json.loads(SOURCES.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def remember_source(src: Source):
    with sources_lock:
        data = load_sources()
        if data.get(src.key, {}).get("url") != src.url:
            data[src.key] = {"kind": src.kind, "url": src.url}
            SOURCES.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def remember_upload(key: str, kind: str, url: str, filename: str):
    with sources_lock:
        sources = load_sources()
        sources[key] = {"kind": kind, "url": url, "name": Path(filename).name[:200]}
        SOURCES.write_text(json.dumps(sources, ensure_ascii=False, indent=1), encoding="utf-8")


def remember_text_source(key: str, text: str):
    with sources_lock:
        sources = load_sources()
        first = next(line for line in text.splitlines() if line.strip())
        sources[key] = {"kind": "text", "url": f"/text/{key}", "name": " ".join(first.split())[:80]}
        SOURCES.write_text(json.dumps(sources, ensure_ascii=False, indent=1), encoding="utf-8")


def image_path(key: str) -> Path | None:
    found = list(IMAGES.glob(f"{key}.*"))
    return found[0] if found else None


def text_path(key: str) -> Path:
    return TEXTS / f"{key}.txt"


def pdf_path(key: str) -> Path:
    return PDFS / f"{key}.pdf"


def pdf_pages_dir(key: str) -> Path:
    return PDFS / key


def html_path(key: str) -> Path:
    return HTMLS / f"{key}.html"


def save_html(key: str, data: bytes):
    path = html_path(key)
    if path.exists() and path.read_bytes() == data:
        return
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def save_pdf(key: str, data: bytes):
    """PDF 원본을 저장한다. 내용이 바뀌었으면(웹 주소의 PDF가 갱신됨) 예전 쪽 그림을 지운다."""
    path = pdf_path(key)
    if path.exists() and path.read_bytes() == data:
        return
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)
    d = pdf_pages_dir(key)
    if d.exists():
        for f in d.iterdir():
            f.unlink()


def source_for(key: str) -> Source | None:
    if key.startswith("w-"):
        info = load_sources().get(key)
        return Source("web", key, info["url"]) if info else None
    if key.startswith("i-"):
        return Source("image", key, f"/image/{key}") if image_path(key) else None
    if key.startswith("t-"):
        return Source("text", key, f"/text/{key}") if text_path(key).exists() else None
    if key.startswith("p-"):
        return Source("pdf", key, f"/pdf/{key}") if pdf_path(key).exists() else None
    if key.startswith("h-"):
        return Source("html", key, f"/html/{key}") if html_path(key).exists() else None
    return Source("arxiv", key, key)


def source_url(key: str) -> str:
    src = source_for(key)
    if not src:
        return ""
    return src.url if src.kind in ("web", "image", "text", "pdf", "html") else f"https://arxiv.org/abs/{key}"


def source_name(key: str) -> str:
    return load_sources().get(key, {}).get("name") or key


def split_slot(slot: str) -> tuple[str, str]:
    """모델 칸 → (모델, 언어)."""
    model, _, lang = slot.partition("@")
    return model, lang if lang in llm.LANGS or llm.CUSTOM_RE.match(lang) else llm.DEFAULT_LANG


def slot_for(model: str, lang: str) -> str:
    return model if lang == llm.DEFAULT_LANG else f"{model}@{lang}"


def slot_label(slot: str) -> str:
    """화면에 보일 이름: gemma4-12b · English."""
    model, lang = split_slot(slot)
    return model if lang == llm.DEFAULT_LANG else f"{model} · {llm.lang_name(lang)}"


def load_custom_langs():
    try:
        data = json.loads(CUSTOM_LANGS.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return
    llm.CUSTOM_LANGS.update({k: v for k, v in data.items() if llm.CUSTOM_RE.match(k) and isinstance(v, str)})


def remember_custom_lang(text: str) -> str:
    """직접 입력한 언어를 기록하고 코드를 돌려준다. 같은 표현이면 같은 코드 (처음 입력한 글자 그대로 보인다)."""
    text = llm.clean_custom(text)
    code = llm.custom_code(text)
    with sources_lock:
        if code not in llm.CUSTOM_LANGS:
            llm.CUSTOM_LANGS[code] = text
            CUSTOM_LANGS.write_text(json.dumps(llm.CUSTOM_LANGS, ensure_ascii=False, indent=1), encoding="utf-8")
    return code


def model_dir(model: str) -> Path:
    d = CACHE / model
    d.mkdir(exist_ok=True)
    return d


def cached_path(model: str, key: str) -> Path | None:
    """arXiv는 버전 지정 시 그 버전, 아니면 캐시된 것 중 최신 버전."""
    d = CACHE / model
    if key.startswith(("w-", "i-", "t-", "p-", "h-")) or "v" in key:
        p = d / f"{key}.html"
        return p if p.exists() else None
    found = sorted(d.glob(f"{key}v*.html"), key=lambda p: int(p.stem.split("v")[-1]))
    return found[-1] if found else None


def checkpoint_path(model: str, key: str) -> Path:
    return model_dir(model) / f"{key}.partial.json"


def where_of(key: str, url: str) -> str:
    if key.startswith("i-"):
        return "이미지"
    if key.startswith("t-"):
        return "텍스트"
    if key.startswith("p-"):
        return "PDF"
    if key.startswith("h-"):
        return "HTML 파일"
    if key.startswith("w-"):
        return urlparse(url).hostname or "web"
    return "arXiv"


def kind_of(key: str, pdf: bool = False) -> str:
    """목록에서 나누는 종류: doc(웹·arXiv), pdf, image, text. PDF였던 웹 주소·arXiv도 pdf."""
    if key.startswith("i-"):
        return "image"
    if key.startswith("t-"):
        return "text"
    return "pdf" if pdf or key.startswith("p-") else "doc"


def doc_info(p: Path, sources: dict) -> dict:
    key, model = p.stem, p.parent.name
    try:
        meta = json.loads(p.with_suffix(".meta.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        meta = {}
    title = meta.get("title")
    if not title:
        m = re.search(r"<title>(.*?)</title>", p.read_text(encoding="utf-8", errors="ignore")[:6000], re.S)
        title = htmllib.unescape(m.group(1).strip()).removeprefix("[번역] ") if m else key
    url = meta.get("url") or (
        sources.get(key, {}).get("url", "") if key.startswith("w-") else f"https://arxiv.org/abs/{key}"
    )
    model_id, lang = split_slot(model)
    src_lang = meta.get("src_lang") or llm.DEFAULT_SRC_LANG
    return {
        "kind": kind_of(key, (p.parent / f"{key}.pages.json").exists()),
        "model": model,
        "llm": model_id,
        "lang": lang,
        "lang_name": llm.lang_name(lang),
        "src_lang": src_lang,
        "src_lang_name": llm.lang_name(src_lang),
        "custom_lang": lang not in llm.LANGS,
        "ocr_engine": meta.get("ocr_engine", ""),
        "key": key,
        "title": title,
        "url": url,
        "where": where_of(key, url),
        "translated_at": meta.get("translated_at") or datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds"),
        "blocks": meta.get("blocks"),
        "failed": meta.get("failed"),
        "seconds": meta.get("seconds"),
    }


def list_docs() -> list[dict]:
    sources = load_sources()
    docs = [doc_info(p, sources) for p in CACHE.glob("*/*.html") if p.parent not in STORES]
    docs.sort(key=lambda d: d["translated_at"], reverse=True)
    return docs


def doc_text(p: Path) -> str:
    mtime = p.stat().st_mtime
    hit = _text_cache.get(str(p))
    if hit and hit[0] == mtime:
        return hit[1]
    raw = p.read_text(encoding="utf-8", errors="ignore")
    raw = re.sub(r"<head\b.*?</head>", " ", raw, flags=re.S | re.I)
    raw = re.sub(r"<(script|style)\b.*?</\1>", " ", raw, flags=re.S | re.I)
    raw = re.sub(r'<div class="pepar-bar">.*', " ", raw, flags=re.S)
    raw = re.sub(r"<[^>]+>", " ", raw)
    text = " ".join(htmllib.unescape(raw).split())
    _text_cache[str(p)] = (mtime, text)
    return text


def search_docs(query: str) -> list[dict]:
    q = " ".join(query.split())
    if len(q) < 2:
        return []
    pat = re.compile(re.escape(q), re.I)
    out = []
    for p in CACHE.glob("*/*.html"):
        if p.parent in STORES:
            continue
        text = doc_text(p)
        m = pat.search(text)
        if m:
            a, b = max(0, m.start() - 60), min(len(text), m.end() + 80)
            out.append(
                {
                    "model": p.parent.name,
                    "key": p.stem,
                    "snippet": ("…" if a else "") + text[a:b] + ("…" if b < len(text) else ""),
                    "count": len(pat.findall(text)),
                }
            )
    return out


def delete_doc(model: str, key: str) -> int:
    """번역 결과 파일을 지우고 삭제된 파일 수를 반환한다. 다른 슬롯에서 안 쓰면 원본도 정리한다."""
    d = CACHE / model
    removed = 0
    for name in (f"{key}.html", f"{key}.meta.json", f"{key}.partial.json", f"{key}.labels.json", f"{key}.pages.json"):
        p = d / name
        if p.exists():
            p.unlink()
            removed += 1
    _text_cache.pop(str(d / f"{key}.html"), None)
    if d.exists() and not any(d.iterdir()):
        d.rmdir()
    others = [p for p in CACHE.glob(f"*/{key}.*") if p.parent not in STORES]
    if key.startswith("i-") and not others and (p := image_path(key)):
        p.unlink()
    if key.startswith("t-") and not others:
        text_path(key).unlink(missing_ok=True)
    if key.startswith("h-") and not others:
        html_path(key).unlink(missing_ok=True)
    if not others and pdf_path(key).exists():
        pdf_path(key).unlink()
        if pdf_pages_dir(key).exists():
            for f in pdf_pages_dir(key).iterdir():
                f.unlink()
            pdf_pages_dir(key).rmdir()
    return removed


load_custom_langs()
