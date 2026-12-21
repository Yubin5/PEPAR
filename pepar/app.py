"""pepar — 논문·웹페이지·PDF·이미지 번역 웹앱."""

import hashlib
import json
import re
import sys
import threading
from pathlib import Path

from flask import Flask, abort, jsonify, redirect, render_template, request, send_file, url_for
from markupsafe import Markup, escape
from werkzeug.exceptions import HTTPException

import auth
import config
import jobs as jobq
import llm
import ocr
import pdfdoc
import storage
import translator
from errors import PeparError

config.load_runtime()

app = Flask(__name__, static_folder=None)
STATIC = Path(__file__).parent / "static"
app.config["MAX_CONTENT_LENGTH"] = 32 * 1024 * 1024
MAX_UPLOAD_READ = 30 * 1024 * 1024 + 1  # 1바이트 더 읽어 한도 초과를 알아낸다

ALLOWED_ASSETS = {
    "index.js": "application/javascript; charset=utf-8",
    "viewer.js": "application/javascript; charset=utf-8",
    "settings.js": "application/javascript; charset=utf-8",
    "style.css": "text/css; charset=utf-8",
}

auth.register(app)


def get_models() -> tuple[list[dict], str]:
    try:
        return llm.list_models(), ""
    except Exception as e:  # noqa: BLE001
        print(f"[pepar] 모델 목록 실패: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
        return (
            [],
            f"LLM 서버({config.settings['llm_url']})에 연결할 수 없습니다. "
            "서버가 실행 중인지, 설정 페이지 또는 config.toml의 llm_url이 맞는지 확인해 주세요.",
        )


def pick_model(requested: str | None) -> str:
    if requested:
        return requested
    model = llm.pick_default_model(get_models()[0])
    if not model:
        raise PeparError("사용할 수 있는 모델이 없습니다. LLM 서버 주소(설정 페이지 또는 config.toml의 llm_url)와 실행 상태를 확인해 주세요.")
    return model


def pick_lang(requested: str | None, text: str | None = None) -> str:
    if requested == "other":
        return storage.remember_custom_lang(text or "")
    if requested and requested not in llm.LANGS:
        abort(400)
    return requested or llm.DEFAULT_LANG


def pick_src_lang(requested: str | None, text: str | None = None) -> str:
    if not requested or requested == llm.DEFAULT_SRC_LANG:
        return llm.DEFAULT_SRC_LANG
    if requested == "other":
        cleaned = (text or "").strip()
        if not cleaned:
            raise PeparError("원문 언어를 입력해 주세요.")
        return storage.remember_custom_lang(cleaned)
    if requested in llm.LANGS or llm.CUSTOM_RE.match(requested):
        return requested
    abort(400)


def wants_json() -> bool:
    return "application/json" in request.headers.get("Accept", "")


def start_fail(msg: str):
    if wants_json():
        return jsonify(error=msg), 400
    return render_template("progress.html", error=msg, model="", key="", src_url=""), 400


def started(slot: str, key: str, src_lang: str = "auto"):
    """번역 요청 응답: 첫 화면(JSON)이면 작업만 시작하고 상태를, 아니면 번역 화면으로 보낸다."""
    q = {"src_lang": src_lang} if src_lang and src_lang != llm.DEFAULT_SRC_LANG else {}
    href = url_for("view", model=slot, key=key, **q)
    if not wants_json():
        return redirect(href)
    job = jobq.jobs.get(f"{slot}/{key}")
    if job and job["stage"] in jobq.ACTIVE:
        status = "running"
    elif storage.cached_path(slot, key):
        status = "done"
    else:
        jobq.start_job(slot, key, src_lang=src_lang)
        status = "started"
    return jsonify(status=status, model=slot, key=key, href=href)


def render_overlay(
    model: str,
    key: str,
    title: str,
    pages: list[dict],
    failed: int,
    source_href: str,
    source_label: str,
    pdf: bool = False,
    src_lang: str = "auto",
    ocr_engine: str = "",
) -> str:
    return render_template(
        "image_view.html",
        model=storage.slot_label(model),
        lang=storage.split_slot(model)[1],
        src_lang=src_lang,
        src_lang_name=llm.lang_name(src_lang) if src_lang and src_lang != llm.DEFAULT_SRC_LANG else "",
        ocr_engine=ocr_engine,
        key=key,
        title=title,
        pages=pages,
        failed=failed,
        retry_url=f"/view/{model}/{key}?retry_failed=1",
        source_href=source_href,
        source_label=source_label,
        pdf=pdf,
        page_pt=[pg.get("pt") for pg in pages] if pdf else [],
    )


def render_image(model: str, key: str, data: dict) -> str:
    page = {"src": f"/image/{key}", "width": data["width"], "height": data["height"], "labels": data["labels"]}
    return render_overlay(
        model,
        key,
        data["title"],
        [page],
        data["failed"],
        f"/image/{key}",
        "원본 이미지",
        src_lang=data.get("src_lang", llm.DEFAULT_SRC_LANG),
        ocr_engine=data.get("ocr_engine", ""),
    )


def render_pdf(model: str, key: str, data: dict) -> str:
    pages = [{**pg, "src": f"/pdf/{key}/{n}.png"} for n, pg in enumerate(data["pages"], 1)]
    return render_overlay(
        model,
        key,
        data["title"],
        pages,
        data["failed"],
        f"/pdf/{key}",
        "원본 PDF",
        pdf=True,
        src_lang=data.get("src_lang", llm.DEFAULT_SRC_LANG),
        ocr_engine=data.get("ocr_engine", ""),
    )


jobq.configure_renderers(
    lambda m, k, d: _with_ctx(render_image, m, k, d),
    lambda m, k, d: _with_ctx(render_pdf, m, k, d),
)


def _with_ctx(fn, *args):
    with app.app_context():
        return fn(*args)


jobq.start_worker()


HTTP_ERRORS = {
    400: "잘못된 요청입니다.",
    404: "찾을 수 없는 페이지입니다. 번역 기록이 삭제되었을 수 있습니다.",
    405: "허용되지 않는 요청입니다.",
    413: f"업로드한 파일이 너무 큽니다 (최대 {app.config['MAX_CONTENT_LENGTH'] // 1024 // 1024}MB).",
    500: "서버에서 오류가 발생했습니다. 서버 로그를 확인해 주세요.",
}


@app.errorhandler(HTTPException)
def http_error(e: HTTPException):
    msg = HTTP_ERRORS.get(e.code, "요청을 처리하지 못했습니다.")
    if request.path.startswith("/api/"):
        return jsonify(error=msg), e.code
    return render_template("progress.html", error=msg, model="", key="", src_url=""), e.code


@app.template_filter("rich")
def rich_text(text: str, math: list | None = None):
    """번역 표시 <x0/>가 있는 글 → HTML. 수식은 이탤릭·위첨자·아래첨자로."""
    out = []
    for k, part in enumerate(re.split(r"<x(\d+)/>", text or "")):
        if k % 2 == 0:
            out.append(escape(part))
            continue
        runs = (math or [])[int(part)] if int(part) < len(math or []) else []
        html = []
        for t, style in runs:
            h = escape(t)
            if "i" in style:
                h = Markup("<i>") + h + Markup("</i>")
            if "^" in style or "_" in style:
                tag = "sup" if "^" in style else "sub"
                h = Markup(f"<{tag}>") + h + Markup(f"</{tag}>")
            html.append(h)
        out.append(Markup('<span class="m">') + Markup("").join(html) + Markup("</span>"))
    return Markup("").join(out)


@app.get("/<any('favicon.ico', 'favicon.svg', 'apple-touch-icon.png'):name>")
def icon(name):
    """파비콘. 로그인 화면에서도 보이도록 로그인 없이 준다."""
    return send_file(STATIC / name, max_age=7 * 86400)


@app.get("/assets/<name>")
def asset(name):
    mime = ALLOWED_ASSETS.get(name)
    if not mime:
        abort(404)
    return send_file(STATIC / name, mimetype=mime, max_age=3600)


@app.get("/")
def index():
    models, models_error = get_models()
    ocr_info = ocr.probe_ocr()
    return render_template(
        "index.html",
        models=models,
        models_error=models_error,
        default_model=llm.pick_default_model(models),
        langs=llm.LANGS,
        default_lang=llm.DEFAULT_LANG,
        default_src_lang=llm.DEFAULT_SRC_LANG,
        ocr_info=ocr_info,
        ocr_fallback_model=config.settings["ocr_fallback_model"],
        text_max=translator.TEXT_MAX,
        auth=bool(auth.PASSWORD),
    )


@app.get("/settings")
def settings_page():
    models, models_error = get_models()
    return render_template(
        "settings.html",
        snapshot=config.public_snapshot(),
        models=models,
        models_error=models_error,
        ocr_info=ocr.probe_ocr(fresh=True),
        auth=bool(auth.PASSWORD),
    )


@app.get("/open")
def open_link():
    try:
        model = pick_model(request.args.get("model"))
        if not storage.MODEL_RE.match(model) or "@" in model:
            abort(400)
        lang = pick_lang(request.args.get("lang"), request.args.get("lang_text"))
        src_lang = pick_src_lang(request.args.get("src_lang"), request.args.get("src_lang_text"))
        if request.args.get("url"):
            src = translator.parse_source(request.args["url"])
        else:
            src = translator.parse_source(request.args.get("pdf_url", ""), pdf=True)
    except PeparError as e:
        return start_fail(str(e))
    storage.remember_source(src)
    return started(storage.slot_for(model, lang), src.key, src_lang=src_lang)


def _check_image_capability(model: str, src_lang: str) -> str | None:
    try:
        models_list = llm.list_models()
    except Exception:  # noqa: BLE001
        models_list = []
    by_id = {m["id"]: m for m in models_list}
    ocr_url = config.settings["ocr_url"]

    if ocr_url:
        info = ocr.probe_ocr(ocr_url)
        if ocr.ocr_supports_lang(src_lang, info if info.get("ok") else None):
            return None
        if ocr.resolve_vlm_model(model, models_list, allow_auto_pick=True):
            return None
        vision = ", ".join(m["id"] for m in models_list if m["vision"])
        hint = f" 사용 가능한 비전 모델: {vision}" if vision else ""
        return (
            f"원문 언어({llm.lang_name(src_lang)})는 현재 OCR 서버에서 지원하지 않아 비전 모델이 필요합니다.{hint} "
            "설정에서 VLM 폴백 모델을 지정하거나 비전 모델을 선택해 주세요."
        )

    if config.settings["ocr_fallback_model"]:
        return None
    if model in by_id and by_id[model]["vision"] is False:
        vision = ", ".join(m["id"] for m in models_list if m["vision"])
        return f"{model}은(는) 이미지를 읽지 못하는 모델입니다. 이미지를 지원하는 모델: {vision}"
    return None


@app.post("/upload")
def upload():
    """같은 이미지·PDF·HTML은 같은 key라 캐시를 다시 쓴다."""
    try:
        model = pick_model(request.form.get("model"))
        if not storage.MODEL_RE.match(model) or "@" in model:
            abort(400)
        lang = pick_lang(request.form.get("lang"), request.form.get("lang_text"))
        src_lang = pick_src_lang(request.form.get("src_lang"), request.form.get("src_lang_text"))
    except PeparError as e:
        return start_fail(str(e))

    html_field = request.files.get("html")
    f = html_field or request.files.get("pdf") or request.files.get("image")
    if not f or not f.filename:
        return start_fail("HTML, PDF 또는 이미지 파일을 골라 주세요.")
    data = f.read(MAX_UPLOAD_READ)
    if data.startswith(b"%PDF-"):
        if len(data) >= MAX_UPLOAD_READ:
            return start_fail(f"PDF가 너무 큽니다 (최대 {MAX_UPLOAD_READ // 1024 // 1024}MB).")
        try:
            pdfdoc.check(data)
        except PeparError as e:
            return start_fail(str(e))
        key = pdfdoc.pdf_key(data)
        storage.save_pdf(key, data)
        storage.remember_upload(key, "pdf", f"/pdf/{key}", f.filename)
        return started(storage.slot_for(model, lang), key, src_lang=src_lang)

    fname_low = f.filename.lower()
    is_html_upload = (
        html_field is not None
        or fname_low.endswith((".html", ".htm", ".xhtml", ".mhtml", ".mht"))
        or (f.mimetype or "").lower() in ("text/html", "application/xhtml+xml", "multipart/related", "message/rfc822")
    )
    if is_html_upload:
        if len(data) >= MAX_UPLOAD_READ:
            return start_fail(f"HTML 파일이 너무 큽니다 (최대 {MAX_UPLOAD_READ // 1024 // 1024}MB).")
        try:
            translator.check_html(data)
        except PeparError as e:
            return start_fail(str(e))
        key = translator.html_key(data)
        storage.save_html(key, data)
        storage.remember_upload(key, "html", f"/html/{key}", f.filename)
        return started(storage.slot_for(model, lang), key, src_lang=src_lang)

    if err := _check_image_capability(model, src_lang):
        return start_fail(err)

    try:
        data, ext, _, _ = ocr.normalize(data)
    except PeparError as e:
        return start_fail(str(e))
    key = ocr.image_key(data)
    if not storage.image_path(key):
        (storage.IMAGES / f"{key}.{ext}").write_bytes(data)
    storage.remember_upload(key, "image", f"/image/{key}", f.filename)
    return started(storage.slot_for(model, lang), key, src_lang=src_lang)


@app.post("/text")
def paste_text():
    """붙여넣은 텍스트를 저장하고 번역을 시작한다."""
    try:
        model = pick_model(request.form.get("model"))
        if not storage.MODEL_RE.match(model) or "@" in model:
            abort(400)
        lang = pick_lang(request.form.get("lang"), request.form.get("lang_text"))
        src_lang = pick_src_lang(request.form.get("src_lang"), request.form.get("src_lang_text"))
    except PeparError as e:
        return start_fail(str(e))
    text = request.form.get("text", "").replace("\r\n", "\n").strip()
    if not text:
        return start_fail("번역할 텍스트를 입력해 주세요.")
    if len(text) > translator.TEXT_MAX:
        return start_fail(f"텍스트가 너무 깁니다 (최대 {translator.TEXT_MAX:,}자).")
    key = "t-" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    path = storage.text_path(key)
    if not path.exists():
        path.write_text(text, encoding="utf-8")
    storage.remember_text_source(key, text)
    return started(storage.slot_for(model, lang), key, src_lang=src_lang)


@app.get("/pdf/<key>")
def pdf_file(key):
    if not storage.KEY_RE.match(key) or not storage.pdf_path(key).exists():
        abort(404)
    return send_file(storage.pdf_path(key), mimetype="application/pdf", max_age=86400)


@app.get("/pdf/<key>/<int:n>.png")
def pdf_page(key, n):
    path = storage.pdf_pages_dir(key) / f"{n}.png"
    if not storage.KEY_RE.match(key) or not path.exists():
        abort(404)
    return send_file(path, max_age=86400)


@app.get("/html/<key>")
def raw_html(key):
    if not storage.KEY_RE.match(key) or not key.startswith("h-") or not storage.html_path(key).exists():
        abort(404)
    raw = storage.html_path(key).read_bytes()
    if translator.is_mhtml(raw):
        resp = send_file(storage.html_path(key), mimetype="text/plain; charset=utf-8", max_age=86400)
    else:
        resp = send_file(storage.html_path(key), mimetype="text/html; charset=utf-8", max_age=86400)
    resp.headers["Content-Security-Policy"] = "sandbox"
    return resp


@app.get("/text/<key>")
def raw_text(key):
    if not storage.KEY_RE.match(key) or not key.startswith("t-") or not storage.text_path(key).exists():
        abort(404)
    return send_file(storage.text_path(key), mimetype="text/plain; charset=utf-8", max_age=86400)


@app.get("/image/<key>")
def image(key):
    if not storage.KEY_RE.match(key) or not key.startswith("i-"):
        abort(404)
    path = storage.image_path(key)
    if not path:
        abort(404)
    return send_file(path, max_age=86400)


@app.get("/view/<model>/<key>")
def view(model, key):
    if not storage.MODEL_RE.match(model) or not storage.KEY_RE.match(key):
        abort(404)
    src_lang = request.args.get("src_lang") or llm.DEFAULT_SRC_LANG
    if src_lang != llm.DEFAULT_SRC_LANG and src_lang not in llm.LANGS and not llm.CUSTOM_RE.match(src_lang):
        abort(400)
    job = jobq.jobs.get(f"{model}/{key}")
    active = job is not None and job["stage"] in jobq.ACTIVE
    if request.args.get("retranslate") == "1":
        if not active:
            storage.checkpoint_path(model, key).unlink(missing_ok=True)
            jobq.start_job(model, key, src_lang=src_lang)
        return redirect(url_for("view", model=model, key=key))
    if request.args.get("retry_failed") == "1":
        model_id = request.args.get("with") or None
        if model_id and (not storage.MODEL_RE.match(model_id) or "@" in model_id):
            abort(400)
        if not active:
            jobq.start_job(model, key, llm_model=model_id, src_lang=src_lang)
        return redirect(url_for("view", model=model, key=key))
    if not active:
        pages = storage.CACHE / model / f"{key}.pages.json"
        if pages.exists():
            return render_pdf(model, key, json.loads(pages.read_text(encoding="utf-8")))
        labels = storage.CACHE / model / f"{key}.labels.json"
        if key.startswith("i-") and labels.exists():
            return render_image(model, key, json.loads(labels.read_text(encoding="utf-8")))
        path = storage.cached_path(model, key)
        if path:
            return path.read_text(encoding="utf-8")
        jobq.start_job(model, key, src_lang=src_lang)
    title = storage.source_name(key) if key.startswith(("i-", "t-", "p-")) else ""
    return render_template(
        "progress.html",
        error="",
        model=model,
        label=storage.slot_label(model),
        key=key,
        src_url=storage.source_url(key),
        title=title,
    )


@app.get("/paper/<key>")
def old_paper_link(key):
    try:
        model = pick_model(None)
    except PeparError as e:
        return render_template("progress.html", error=str(e), model="", key="", src_url=""), 503
    return redirect(url_for("view", model=model, key=key))


@app.get("/api/docs")
def api_docs():
    return jsonify(storage.list_docs())


@app.delete("/api/docs/<model>/<key>")
def api_delete_doc(model, key):
    if not storage.MODEL_RE.match(model) or not storage.KEY_RE.match(key):
        abort(404)
    job = jobq.jobs.get(f"{model}/{key}")
    if job and job["stage"] in jobq.ACTIVE:
        return jsonify(error="번역 중인 문서는 지울 수 없습니다."), 409
    removed = storage.delete_doc(model, key)
    jobq.jobs.pop(f"{model}/{key}", None)
    if not removed:
        return jsonify(error="문서를 찾지 못했습니다."), 404
    return jsonify(ok=True)


@app.get("/api/search")
def api_search():
    return jsonify(storage.search_docs(request.args.get("q", "")))


@app.get("/api/jobs")
def api_jobs():
    return jsonify(jobq.list_jobs())


@app.delete("/api/jobs/<model>/<key>")
def close_job(model, key):
    if not jobq.cancel_or_dismiss(model, key):
        return jsonify(error="해당 작업이 없습니다."), 404
    return jsonify(ok=True)


@app.get("/api/jobs/<model>/<key>")
def job_status(model, key):
    job = jobq.jobs.get(f"{model}/{key}")
    if not job:
        return jsonify(stage="done" if storage.cached_path(model, key) else "unknown")
    return jsonify(jobq.job_view(job))


@app.get("/api/settings")
def api_get_settings():
    return jsonify({**config.public_snapshot(), "ocr_status": ocr.probe_ocr(fresh=True)})


@app.post("/api/settings")
def api_save_settings():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify(error="JSON 형식의 설정 데이터가 필요합니다."), 400
    try:
        snapshot = config.update_runtime(body)
    except PeparError as e:
        return jsonify(error=str(e)), 400
    ocr.clear_health_cache()
    return jsonify({**snapshot, "ocr_status": ocr.probe_ocr(fresh=True)})


@app.post("/api/settings/reset")
def api_reset_settings():
    snapshot = config.reset_runtime()
    ocr.clear_health_cache()
    return jsonify({**snapshot, "ocr_status": ocr.probe_ocr(fresh=True)})


@app.post("/api/settings/test")
def api_test_settings():
    body = request.get_json(silent=True) or {}
    kind = body.get("kind")
    url = str(body.get("url") or "").strip()
    if kind == "llm":
        if not url:
            return jsonify(ok=False, error="LLM 서버 주소를 입력해 주세요."), 400
        try:
            endpoint = config.llm_endpoint(config._check_http_url(url, "LLM 서버"))
            models = llm.list_models(endpoint)
        except PeparError as e:
            return jsonify(ok=False, error=str(e)), 400
        except Exception as e:  # noqa: BLE001
            return jsonify(ok=False, error=f"연결 실패: {llm.describe_request_error(e)}"), 200
        return jsonify(
            ok=True,
            endpoint=endpoint,
            count=len(models),
            loaded=[m["id"] for m in models if m["loaded"]],
            models=models,
        )
    if kind == "ocr":
        if not url:
            return jsonify(ok=True, configured=False, message="OCR 서버 주소가 비어 있어 비전 LLM OCR을 사용합니다.")
        try:
            endpoint = config.ocr_endpoint(config._check_http_url(url, "OCR 서버"))
        except PeparError as e:
            return jsonify(ok=False, error=str(e)), 400
        info = ocr.probe_ocr(endpoint, fresh=True)
        return jsonify(info)
    return jsonify(ok=False, error="테스트 종류(llm 또는 ocr)를 지정해 주세요."), 400


if __name__ == "__main__":
    from werkzeug.serving import make_server

    hosts = config.settings["host"]
    port = config.settings["port"]
    servers = [make_server(h, port, app, threaded=True) for h in hosts]
    for s in servers[1:]:
        threading.Thread(target=s.serve_forever, daemon=True).start()
    print("pepar listening on", ", ".join(f"http://{h}:{port}" for h in hosts), flush=True)
    servers[0].serve_forever()
