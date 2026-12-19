"""arXiv 논문·웹페이지·붙여넣은 텍스트를 수집·분할해 로컬 LLM으로 번역하고 HTML을 조립한다."""

import copy
import hashlib
import json
import re
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urldefrag, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

import config
import llm
import netguard
from errors import Cancelled, LLMUnavailable, PeparError
from storage import Source

MAX_BLOCKS = 3000
TEXT_MAX = 200_000

ARXIV_ID = re.compile(r"(\d{4}\.\d{4,5})(v\d+)?")
BARE_ARXIV_ID = re.compile(r"^(?:arxiv:)?(\d{4}\.\d{4,5}(?:v\d+)?)$", re.I)

UA_PEPAR = {"User-Agent": "pepar/0.1 (personal paper translator)"}
UA_BROWSER = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}

# 하위 호환용 심볼 재노출
TOKEN = llm.TOKEN
OLD_TOKEN = llm.OLD_TOKEN
LANGS = llm.LANGS
DEFAULT_LANG = llm.DEFAULT_LANG
DEFAULT_SRC_LANG = llm.DEFAULT_SRC_LANG
CUSTOM_LANGS = llm.CUSTOM_LANGS
CUSTOM_RE = llm.CUSTOM_RE
settings = config.settings
custom_code = llm.custom_code
clean_custom = llm.clean_custom
is_lang = llm.is_lang
is_src_lang = llm.is_src_lang
lang_name = llm.lang_name
worth = llm.worth
batches = llm.batches
system_prompt = llm.system_prompt
list_models = llm.list_models
pick_default_model = llm.pick_default_model
describe_request_error = llm.describe_request_error
translate_batch = llm.translate_batch
_post = llm.post


class PdfFound(Exception):
    """가져온 문서가 PDF였다. app/jobs가 PDF 번역으로 넘긴다."""

    def __init__(self, data: bytes, url: str):
        super().__init__(url)
        self.data, self.url = data, url


def unwrap_viewer(url: str) -> str:
    """웹 PDF 뷰어로 감싼 주소면 안쪽 PDF 주소를. PDF.js(viewer.html?file=...), Google Docs·Drive 뷰어(?url=...)."""
    u = urlparse(url)
    q = parse_qs(u.query)
    if u.path.endswith("viewer.html") and q.get("file"):
        return urljoin(url, q["file"][0])
    if u.hostname in ("docs.google.com", "drive.google.com") and ("viewer" in u.path or "gview" in u.path) and q.get("url"):
        return q["url"][0]
    return url


def _web(url: str) -> Source:
    return Source("web", "w-" + hashlib.sha1(url.encode()).hexdigest()[:12], url)


def parse_source(text: str, pdf: bool = False) -> Source:
    """pdf: PDF 탭의 링크 칸. arXiv도 웹(HTML) 버전이 아니라 그 논문의 PDF를 번역한다."""
    text = text.strip()
    if not text:
        raise PeparError("URL이나 arXiv ID를 입력해 주세요.")
    m = BARE_ARXIV_ID.match(text)
    if m:
        return _web(f"https://arxiv.org/pdf/{m.group(1)}") if pdf else Source("arxiv", m.group(1), m.group(1))
    if not re.match(r"^https?://", text, re.I):
        if " " in text or "." not in text:
            raise PeparError("URL이나 arXiv ID를 인식하지 못했습니다.")
        text = "https://" + text
    host = urlparse(text).hostname or ""
    if host == "arxiv.org" or host.endswith(".arxiv.org"):
        m = ARXIV_ID.search(urlparse(text).path)
        if not m:
            raise PeparError("arXiv 링크에서 논문 ID를 찾지 못했습니다.")
        arxiv_id = m.group(1) + (m.group(2) or "")
        return _web(f"https://arxiv.org/pdf/{arxiv_id}") if pdf else Source("arxiv", arxiv_id, arxiv_id)
    url = urldefrag(unwrap_viewer(text))[0]
    if url != urldefrag(text)[0] and not re.match(r"^https?://", url, re.I):
        raise PeparError("PDF 뷰어 주소에서 PDF 파일 주소를 찾지 못했습니다.")
    return _web(url)


@dataclass
class Doc:
    soup: BeautifulSoup
    url: str
    key: str
    kind: str
    title: str
    context: str
    items: list = field(default_factory=list)
    keep_scripts: bool = False
    lang: str = "ko"


ARXIV_BLOCKS = "article.ltx_document p.ltx_p, article.ltx_document .ltx_title, article.ltx_document figcaption"
ARXIV_ATOMIC = "math, cite, a, .ltx_tag, .ltx_note, .ltx_pubnotes, img, svg"

WEB_BLOCKS = "p, h1, h2, h3, h4, h5, h6, li, dt, dd, figcaption, blockquote, td, th, caption, summary, div"
WEB_ATOMIC = "pre, code, kbd, samp, var, math, img, svg, picture, video, audio, iframe, sup, br, input, select, textarea, button"
WEB_PAIRS = "a, em, strong, b, i, u, mark"
SKIP_ROLES = ["navigation", "contentinfo", "search", "banner"]
WEB_SKIP = ["nav", "footer", "aside", "form", "pre", "code", "button", "template", "svg", "math", "select", "textarea"]
SEG_CLASS = "pepar-seg"


def _outermost(nodes):
    chosen = set()
    for n in nodes:
        if not any(id(p) in chosen for p in n.parents):
            chosen.add(id(n))
            yield n


def _text(el) -> str:
    return " ".join(el.get_text(" ").split())


def protect(el, atomic: str, pairs: str | None) -> tuple[str, list[str], dict[int, str]]:
    """보존할 요소를 <xN/>로, 링크·강조를 <tN>…</tN>로 치환한다."""
    saved: list[str] = []
    closers: dict[int, str] = {}
    for node in list(_outermost(el.select(atomic))):
        saved.append(str(node))
        node.replace_with(f"<x{len(saved) - 1}/>")
    if pairs:
        for node in el.select(pairs):
            n = len(saved)
            shell = copy.copy(node)
            shell.clear()
            s = str(shell)
            saved.append(s[: s.rindex("</")] if "</" in s else s)
            closers[n] = f"</{node.name}>"
            node.insert_before(f"<t{n}>")
            node.insert_after(f"</t{n}>")
            node.unwrap()
    return " ".join(el.get_text().split()), saved, closers


def _add_item(doc: Doc, el, atomic: str, pairs: str | None):
    orig = el.decode_contents()
    text, saved, closers = protect(el, atomic, pairs)
    if not llm.worth(llm.TOKEN.sub("", text), doc.lang):
        el.clear()
        el.append(BeautifulSoup(orig, "html.parser"))
        return
    doc.items.append({"el": el, "orig": orig, "text": text, "saved": saved, "closers": closers})


def _split_at_br(soup, el):
    """<br>로 나뉜 블록은 줄 구간마다 따로 번역한다."""
    if not el.find("br", recursive=False):
        return [el]
    runs, cur = [], []
    for node in list(el.contents):
        if getattr(node, "name", None) == "br":
            runs.append(cur)
            cur = []
        else:
            cur.append(node)
    runs.append(cur)
    units = []
    for run in runs:
        if not any((n.get_text() if hasattr(n, "get_text") else str(n)).strip() for n in run):
            continue
        span = soup.new_tag("span", attrs={"class": SEG_CLASS})
        run[0].insert_before(span)
        for n in run:
            span.append(n.extract())
        units.append(span)
    return units


def load_arxiv(src: Source, lang: str = "ko") -> Doc:
    try:
        r = requests.get(f"https://arxiv.org/html/{src.url}", headers=UA_PEPAR, timeout=60)
    except requests.RequestException as e:
        raise PeparError(f"arXiv에서 논문을 가져오지 못했습니다: {llm.describe_request_error(e)}") from e
    if r.status_code == 404:
        try:
            p = requests.get(f"https://arxiv.org/pdf/{src.url}", headers=UA_PEPAR, timeout=120)
        except requests.RequestException as e:
            raise PeparError(f"arXiv에서 논문 PDF를 가져오지 못했습니다: {llm.describe_request_error(e)}") from e
        if p.status_code == 200 and p.content.startswith(b"%PDF-"):
            raise PdfFound(p.content, p.url)
        raise PeparError("arXiv에서 이 논문을 찾지 못했습니다 (HTML·PDF 모두 없음). 논문 ID가 맞는지 확인해 주세요.")
    if r.status_code >= 400:
        raise PeparError(f"arXiv에서 논문을 가져오지 못했습니다 (HTTP {r.status_code}).")
    soup = BeautifulSoup(r.content, "lxml")
    if not soup.select_one("article.ltx_document"):
        raise PeparError("arXiv HTML 논문 본문을 찾지 못했습니다.")
    m = re.search(rf"arXiv:({re.escape(src.url.split('v')[0])}v\d+)", soup.get_text(" "))
    resolved = m.group(1) if m else src.url

    parts, title = [], ""
    t = soup.select_one("h1.ltx_title_document")
    if t:
        t = copy.copy(t)
        for n in t.select(".ltx_pubnotes, .ltx_note"):
            n.decompose()
        title = _text(t)
        parts.append("Title: " + title)
    abstract = soup.select_one(".ltx_abstract")
    if abstract:
        parts.append("Abstract: " + _text(abstract).removeprefix("Abstract").strip())

    doc = Doc(soup, r.url, resolved, "arxiv", title, "\n".join(parts), lang=lang)
    for el in _outermost(soup.select(ARXIV_BLOCKS)):
        if el.find_parent(class_=re.compile(r"ltx_(bibliography|tabular|equation)")):
            continue
        _add_item(doc, el, ARXIV_ATOMIC, None)
    return doc


def load_web(src: Source, keep_scripts: bool | None = None, lang: str = "ko") -> Doc:
    if keep_scripts is None:
        keep_scripts = config.settings["keep_scripts"]
    try:
        r = netguard.fetch(src.url, UA_BROWSER, config.settings["allow_private_urls"])
    except requests.RequestException as e:
        raise PeparError(f"페이지를 가져오지 못했습니다: {llm.describe_request_error(e)}") from e
    if r.status_code in (401, 403, 429, 503) and (r.headers.get("cf-mitigated") or "cloudflare" in r.headers.get("server", "").lower()):
        raise PeparError(f"사이트의 봇 차단(Cloudflare)에 막혀 페이지를 가져올 수 없습니다 (HTTP {r.status_code}).")
    if r.status_code in (401, 403):
        raise PeparError(f"사이트가 접근을 거부했습니다 (HTTP {r.status_code}). 로그인이 필요하거나 봇을 차단하는 사이트일 수 있습니다.")
    if r.status_code >= 400:
        raise PeparError(f"페이지를 가져오지 못했습니다 (HTTP {r.status_code}).")
    ctype = r.headers.get("content-type", "")
    if "pdf" in ctype or r.content.startswith(b"%PDF-"):
        raise PdfFound(r.content, r.url)
    if "html" not in ctype and "xml" not in ctype:
        raise PeparError(f"HTML 페이지도 PDF도 아닙니다 ({ctype.split(';')[0] or '알 수 없는 형식'}).")
    soup = BeautifulSoup(r.content, "lxml")
    if not soup.body:
        raise PeparError("페이지 본문이 비어 있습니다.")

    base = r.url
    if soup.base and soup.base.get("href"):
        base = urljoin(r.url, soup.base["href"])
        soup.base.decompose()
    if not keep_scripts:
        for t in soup(["script", "noscript"]):
            t.decompose()
    for meta in soup.find_all("meta", attrs={"http-equiv": re.compile("content-security-policy", re.I)}):
        meta.decompose()
    for img in soup.find_all("img"):
        lazy = img.get("data-src") or img.get("data-lazy-src")
        if lazy and (not img.get("src") or img["src"].startswith("data:")):
            img["src"] = lazy

    title = _text(soup.title) if soup.title else ""
    desc = soup.find("meta", attrs={"name": "description"}) or soup.find("meta", attrs={"property": "og:description"})
    root = soup.select_one("main") or soup.select_one('[role="main"]') or soup.select_one("article") or soup.body
    parts = [f"Title: {title}"] if title else []
    if desc and desc.get("content"):
        parts.append("Description: " + desc["content"].strip())
    parts.append("Beginning of the page: " + _text(root)[:1200])

    doc = Doc(soup, base, src.key, "web", title, "\n".join(parts), keep_scripts=keep_scripts, lang=lang)
    blocks = root.select(WEB_BLOCKS)
    block_ids = {id(b) for b in blocks}
    has_inner = {id(p) for b in blocks for p in b.parents if id(p) in block_ids}
    for el in blocks:
        if id(el) in has_inner:
            continue
        if el.find_parent(WEB_SKIP) or el.find_parent(attrs={"role": SKIP_ROLES}) or el.get("aria-hidden") == "true":
            continue
        lang_link = el.find(lambda t: t.name == "a" and (t.get("hreflang") or t.get("lang")))
        if lang_link and _text(lang_link) == _text(el):
            continue
        for unit in _split_at_br(soup, el):
            _add_item(doc, unit, WEB_ATOMIC, WEB_PAIRS)
        if len(doc.items) > MAX_BLOCKS:
            raise PeparError(f"페이지가 너무 깁니다 (번역 블록 {MAX_BLOCKS}개 초과).")
    if not doc.items:
        raise PeparError("번역할 본문을 찾지 못했습니다. 자바스크립트로만 그려지는 페이지일 수 있습니다.")
    return doc


# ---------------------------------------------------------------- 붙여넣은 텍스트

_BULLET = re.compile(r"^\s*([-*•·▪◦‣]|\d+[.)]|[a-zA-Z][.)])\s")
_CJK_END = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7a3]")
TEXT_CSS = """
  :root { --bg: #fafaf9; --fg: #1c1a17; --muted: #6b6760; }
  @media (prefers-color-scheme: dark) { :root { --bg: #161615; --fg: #ecebe8; --muted: #9c9890; } }
  body { margin: 0; background: var(--bg); color: var(--fg); font: 17px/1.75 system-ui, "Pretendard", "Noto Sans KR", sans-serif; }
  main.pepar-text { max-width: 760px; margin: 0 auto; padding: 40px 16px 120px; }
  .para { margin: 0 0 1.1em; } .para p { margin: 0; overflow-wrap: anywhere; }
"""


def _width(line: str) -> int:
    return len(line) + len(_CJK_END.findall(line))


def _hard_wrapped(lines: list[str]) -> bool:
    widths = [_width(line) for line in lines]
    top = max(widths)
    return top >= 30 and all(w >= 0.75 * top for w in widths[:-1])


def text_paragraphs(text: str) -> list[list[str]]:
    """붙여넣은 텍스트 → 문단마다 줄 목록 (복사하며 끊긴 줄은 잇는다)."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    paras = []
    for block in re.split(r"\n\s*\n", text):
        lines = [" ".join(line.split()) for line in block.split("\n") if line.strip()]
        if not lines:
            continue
        if len(lines) > 1 and (any(_BULLET.match(line) for line in lines) or not _hard_wrapped(lines)):
            paras.append(lines)
            continue
        joined = lines[0]
        for line in lines[1:]:
            if joined.endswith("-") and line[:1].islower():
                joined = joined[:-1] + line
            else:
                joined += ("" if _CJK_END.match(joined[-1]) and _CJK_END.match(line[0]) else " ") + line
        paras.append([joined])
    return paras


def load_text(src: Source, text: str, lang: str = "ko") -> Doc:
    if len(text) > TEXT_MAX:
        raise PeparError(f"텍스트가 너무 깁니다 (최대 {TEXT_MAX:,}자).")
    paras = text_paragraphs(text)
    if not paras:
        raise PeparError("번역할 텍스트가 비어 있습니다.")
    title = paras[0][0][:80]
    soup = BeautifulSoup(
        f'<!doctype html><html><head><title></title><link rel="icon" href="/favicon.svg" type="image/svg+xml"><style>{TEXT_CSS}</style></head>'
        '<body><main class="pepar-text"></main></body></html>',
        "lxml",
    )
    soup.title.string = title
    main = soup.select_one("main")
    for lines in paras:
        div = soup.new_tag("div", attrs={"class": "para"})
        for line in lines:
            p = soup.new_tag("p")
            p.string = line
            div.append(p)
        main.append(div)
    doc = Doc(soup, src.url, src.key, "text", title, "Beginning of the text: " + text[:1200], lang=lang)
    for p in main.select("p"):
        _add_item(doc, p, "br", None)
        if len(doc.items) > MAX_BLOCKS:
            raise PeparError(f"텍스트가 너무 깁니다 (번역 블록 {MAX_BLOCKS}개 초과).")
    if not doc.items:
        raise PeparError("번역할 글자가 없습니다. 이미 번역할 언어로 된 글일 수 있습니다.")
    return doc


def load(src: Source, keep_scripts: bool | None = None, lang: str = "ko", text: str | None = None) -> Doc:
    if src.kind == "text":
        return load_text(src, text or "", lang)
    return load_arxiv(src, lang) if src.kind == "arxiv" else load_web(src, keep_scripts, lang)


PEPAR_HEAD = """
<style>
  .pepar-bar { position: fixed; right: 16px; bottom: 16px; z-index: 2147483647; display: flex; gap: 8px;
    align-items: center; font: 14px/1.2 system-ui, sans-serif; }
  .pepar-bar a, .pepar-bar button { padding: 8px 12px; border-radius: 8px; border: 1px solid #8884;
    background: #1f6feb; color: #fff; cursor: pointer; text-decoration: none; font: inherit; }
  .pepar-bar a { background: #444; }
  .pepar-bar .pepar-model { padding: 4px 8px; border-radius: 6px; background: #0008; color: #fff; font-size: 12px; }
  .pepar-bar a.pepar-retry { background: #d29922; }
  .pepar-untranslated { border-left: 3px dotted #d29922; padding-left: 6px; }
</style>
"""

PEPAR_SCRIPT = """
(() => {
  const cfg = JSON.parse(document.getElementById('pepar-config').textContent);
  const btn = document.getElementById('pepar-toggle');
  const norm = s => s.replace(/\\s+/g, ' ').trim();
  let showingOrig = false;

  btn.addEventListener('click', () => {
    document.querySelectorAll('[data-pepar-alt]').forEach(el => {
      const cur = el.innerHTML;
      el.innerHTML = el.dataset.peparAlt;
      el.dataset.peparAlt = cur;
    });
    showingOrig = !showingOrig;
    btn.textContent = showingOrig ? '번역 보기' : '원문 보기';
  });

  const copyBtn = document.getElementById('pepar-copy');
  if (copyBtn) copyBtn.addEventListener('click', async () => {
    const text = [...document.querySelectorAll('main.pepar-text .para')]
      .map(d => [...d.querySelectorAll('p')].map(p => p.textContent).join('\\n')).join('\\n\\n');
    let ok = false;
    try { await navigator.clipboard.writeText(text); ok = true; } catch {}
    if (!ok) {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed'; ta.style.opacity = '0';
      document.body.append(ta);
      ta.select();
      try { ok = document.execCommand('copy'); } catch {}
      ta.remove();
    }
    const label = copyBtn.textContent;
    copyBtn.textContent = ok ? '복사됨' : '복사 실패';
    setTimeout(() => { copyBtn.textContent = label; }, 1500);
  });

  if (!cfg.map) return;

  function reapply() {
    if (showingOrig) return;
    for (const el of document.querySelectorAll(cfg.blocks)) {
      if (el.closest('.pepar-bar') || el.querySelector(cfg.blocks)) continue;
      const ko = cfg.map[norm(el.textContent)];
      if (ko !== undefined) {
        el.dataset.peparAlt = el.innerHTML;
        el.innerHTML = ko;
      }
    }
  }
  let timer;
  new MutationObserver(() => { clearTimeout(timer); timer = setTimeout(reapply, 120); })
    .observe(document.documentElement, { childList: true, subtree: true, characterData: true });
  reapply();

  document.addEventListener('click', e => {
    const a = e.target.closest && e.target.closest('a[data-pepar-hash]');
    if (!a || e.defaultPrevented) return;
    const id = decodeURIComponent(a.dataset.peparHash.slice(1));
    const target = id ? (document.getElementById(id) || document.getElementsByName(id)[0]) : document.body;
    if (!target) return;
    e.preventDefault();
    target.scrollIntoView();
    history.replaceState(null, '', '#' + id);
  });
})();
"""

SKIP_URL = ("#", "data:", "javascript:", "mailto:", "tel:")


def html_escape(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _bar_html(doc: Doc, model: str, home: str, failed: int, retry_url: str | None) -> str:
    src_label = {"arxiv": "arXiv 원문", "text": "원문 텍스트"}.get(doc.kind, "원문 페이지")
    copy_btn = '<button id="pepar-copy" type="button">복사</button>' if doc.kind == "text" else ""
    retry = ""
    if failed and retry_url:
        retry = f'<a class="pepar-retry" href="{html_escape(retry_url)}" title="번역에 실패한 블록만 다시 번역">실패 {failed}블록 재번역</a>'
    return (
        '<div class="pepar-bar">'
        f'<span class="pepar-model">{html_escape(model)}</span>'
        f"{retry}"
        f'<a href="{html_escape(home)}">PEPAR</a>'
        f'<a href="{html_escape(doc.url)}" target="_blank" rel="noopener">{src_label}</a>'
        f"{copy_btn}"
        '<button id="pepar-toggle" type="button">원문 보기</button>'
        "</div>"
    )


def _absolutize(soup, base: str):
    for tag in soup.find_all(True):
        for attr in ("src", "href", "data", "poster", "action"):
            v = tag.get(attr)
            if isinstance(v, str) and v and not v.startswith(SKIP_URL):
                tag[attr] = urljoin(base, v)
        srcset = tag.get("srcset")
        if isinstance(srcset, str) and srcset:
            parts = []
            for c in srcset.split(","):
                bits = c.strip().split(None, 1)
                if bits:
                    bits[0] = urljoin(base, bits[0])
                    parts.append(" ".join(bits))
            tag["srcset"] = ", ".join(parts)


def _restore(translated: str, it: dict) -> str:
    out, pos = [], 0
    for m in llm.TOKEN.finditer(translated):
        out.append(html_escape(translated[pos : m.start()]))
        n = int(m.group(3))
        if m.group(1):
            out.append(it["closers"].get(n, ""))
        elif n < len(it["saved"]):
            out.append(it["saved"][n])
        pos = m.end()
    out.append(html_escape(translated[pos:]))
    return "".join(out)


def _migrate_checkpoint(saved: dict) -> dict:
    """예전 ⟦n⟧ 체크포인트를 태그 형식으로 바꾼다."""
    def conv(s: str, pairs: set) -> str:
        return llm.OLD_TOKEN.sub(
            lambda m: f"</t{m.group(2)}>" if m.group(1) else (f"<t{m.group(2)}>" if m.group(2) in pairs else f"<x{m.group(2)}/>"),
            s,
        )

    out = {}
    for k, v in saved.items():
        if "⟦" in k or "⟦" in v:
            pairs = {m.group(2) for m in llm.OLD_TOKEN.finditer(k) if m.group(1)}
            k, v = conv(k, pairs), conv(v, pairs)
        out[k] = v
    return out


def build(doc: Doc, translations: dict[int, str], model: str, home: str, retry_url: str | None = None) -> str:
    soup = doc.soup
    reapply_map = {}
    for i, it in enumerate(doc.items):
        el = it["el"]
        el.clear()
        if i in translations:
            ko = _restore(translations[i], it)
            el.append(BeautifulSoup(ko, "html.parser"))
            el["data-pepar-alt"] = it["orig"]
            if doc.keep_scripts:
                orig_text = " ".join(BeautifulSoup(it["orig"], "html.parser").get_text().split())
                reapply_map[orig_text] = el.decode_contents()
        else:
            el.append(BeautifulSoup(it["orig"], "html.parser"))
            el["class"] = el.get("class", []) + ["pepar-untranslated"]
    if doc.keep_scripts:
        for a in soup.select('a[href^="#"]'):
            a["data-pepar-hash"] = a["href"]
    _absolutize(soup, doc.url)
    if soup.html:
        soup.html["lang"] = doc.lang
    head = soup.head
    if head is None:
        head = soup.new_tag("head")
        soup.html.insert(0, head)
    for meta in head.find_all("meta", charset=True):
        meta.decompose()
    head.insert(0, BeautifulSoup('<meta charset="utf-8">', "html.parser"))
    if doc.keep_scripts:
        base = soup.new_tag("base", href=doc.url)
        head.insert(1, base)
    if soup.title and soup.title.string:
        soup.title.string = "[번역] " + soup.title.string
    head.append(BeautifulSoup(PEPAR_HEAD, "html.parser"))
    failed = len(doc.items) - len(translations)
    cfg = {"map": reapply_map if doc.keep_scripts else None, "blocks": f"{WEB_BLOCKS}, span.{SEG_CLASS}"}
    cfg_json = json.dumps(cfg, ensure_ascii=False).replace("</", "<\\/")
    soup.body.append(BeautifulSoup(_bar_html(doc, model, home, failed, retry_url), "html.parser"))
    soup.body.append(
        BeautifulSoup(
            f'<script type="application/json" id="pepar-config">{cfg_json}</script><script>{PEPAR_SCRIPT}</script>',
            "html.parser",
        )
    )
    return str(soup)


def run(
    src: Source,
    model: str,
    on_progress=lambda stage, done, total, **info: None,
    home: str = "/",
    checkpoint=None,
    keep_scripts: bool | None = None,
    retry_url: str | None = None,
    label: str | None = None,
    lang: str = "ko",
    src_lang: str = "auto",
    text: str | None = None,
):
    """(key, 제목, 번역 HTML, 실패 블록 수). checkpoint에 {원문: 번역문}을 저장해 끊겨도 이어서 번역한다."""
    on_progress("fetching", 0, 0)
    doc = load(src, keep_scripts, lang, text)
    items = doc.items
    total = len(items)
    system = llm.system_prompt(doc.context, doc.kind, lang, src_lang=src_lang)

    saved = {}
    if checkpoint and checkpoint.exists():
        try:
            saved = _migrate_checkpoint(json.loads(checkpoint.read_text(encoding="utf-8")))
        except ValueError:
            saved = {}
    translations = {i: saved[it["text"]] for i, it in enumerate(items) if it["text"] in saved}
    todo = [i for i in range(total) if i not in translations]

    done = total - len(todo)
    on_progress("translating", done, total, title=doc.title)
    for idxs in llm.batches([items[i] for i in todo]):
        real = [todo[k] for k in idxs]
        new = llm.translate_batch(model, system, items, real)
        translations.update(new)
        if checkpoint:
            saved.update({items[i]["text"]: t for i, t in new.items()})
            checkpoint.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        done += len(real)
        on_progress("translating", done, total)
    return doc.key, doc.title, build(doc, translations, label or model, home, retry_url), total - len(translations)
