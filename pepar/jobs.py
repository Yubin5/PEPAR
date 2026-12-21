"""번역 작업 큐, 단일 백그라운드 워커, ETA 계산 및 실패 기록 관리."""

import json
import queue
import threading
import time
import traceback
from datetime import datetime

from PIL import Image

import llm
import ocr
import pdfdoc
import storage
import translator
from errors import Cancelled, PeparError

ACTIVE = ("queued", "fetching", "reading", "translating")
FAILED = storage.CACHE / "failed_jobs.json"
FAILED_KEEP = 24 * 3600

jobs: dict[str, dict] = {}
jobs_lock = threading.Lock()
work: "queue.Queue[dict]" = queue.Queue()
sec_per_block = 7.0

# app.py가 등록하는 오버레이 HTML 렌더러
_render_image = None
_render_pdf = None
_worker_started = False


def configure_renderers(render_image, render_pdf):
    global _render_image, _render_pdf
    _render_image = render_image
    _render_pdf = render_pdf


def save_failed():
    now = time.time()
    failed = [
        {k: v for k, v in j.items() if k in ("model", "key", "url", "title", "stage", "message", "queued_at", "finished_at")}
        for j in list(jobs.values())
        if j["stage"] == "error" and now - j.get("finished_at", now) < FAILED_KEEP
    ]
    FAILED.write_text(json.dumps(failed, ensure_ascii=False, indent=1), encoding="utf-8")


def load_failed():
    try:
        failed = json.loads(FAILED.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return
    now = time.time()
    for j in failed:
        if now - j.get("finished_at", 0) < FAILED_KEEP:
            jobs.setdefault(f"{j['model']}/{j['key']}", {"done": 0, "total": 0, **j})


def _translate_image(model, key, title, progress, checkpoint, model_id, lang, src_lang) -> tuple[str, int, str]:
    path = storage.image_path(key)
    labels, failed, engine = ocr.run(model_id, path.read_bytes(), progress, checkpoint=checkpoint, lang=lang, src_lang=src_lang)
    with Image.open(path) as img:
        width, height = img.size
    data = {
        "title": title,
        "labels": labels,
        "failed": failed,
        "width": width,
        "height": height,
        "src_lang": src_lang,
        "ocr_engine": engine,
    }
    (storage.model_dir(model) / f"{key}.labels.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return _render_image(model, key, data), failed, engine


def _translate_pdf(model, key, title, progress, checkpoint, model_id, lang, src_lang) -> tuple[str, int, str]:
    pages, failed, engine = pdfdoc.run(
        model_id, storage.pdf_path(key), storage.pdf_pages_dir(key), progress, checkpoint=checkpoint, lang=lang, src_lang=src_lang
    )
    data = {"title": title, "pages": pages, "failed": failed, "src_lang": src_lang, "ocr_engine": engine}
    (storage.model_dir(model) / f"{key}.pages.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return _render_pdf(model, key, data), failed, engine


def _worker():
    global sec_per_block
    while True:
        job = work.get()
        if job.get("cancel"):
            continue
        model, key = job["model"], job["key"]
        base, lang = storage.split_slot(model)
        model_id = job.get("llm") or base
        src_lang = job.get("src_lang") or llm.DEFAULT_SRC_LANG
        llm.should_stop = lambda: bool(job.get("cancel"))

        def progress(stage, done, total, **info):
            if job.get("cancel"):
                raise Cancelled
            job.update(stage=stage, done=done, total=total, **info)
            if stage == "translating" and "started" not in job:
                job["started"] = time.time()
                job["resumed"] = done

        try:
            if not llm.is_lang(lang):
                raise PeparError("직접 입력한 언어 기록(langs.json)을 찾을 수 없습니다. 첫 화면에서 언어를 다시 입력해 주세요.")
            if not llm.is_src_lang(src_lang):
                raise PeparError("직접 입력한 원문 언어 기록(langs.json)을 찾을 수 없습니다. 첫 화면에서 언어를 다시 입력해 주세요.")
            src = storage.source_for(key)
            if src is None:
                raise PeparError("원본 URL 기록을 찾을 수 없습니다. 첫 화면에서 다시 입력해 주세요.")
            checkpoint = storage.checkpoint_path(model, key)
            t0 = time.time()
            retry_url = f"/view/{model}/{key}?retry_failed=1"
            ocr_engine = ""
            if src.kind == "image":
                resolved, title = key, storage.source_name(key)
                job["title"] = title
                html, failed, ocr_engine = _translate_image(model, key, title, progress, checkpoint, model_id, lang, src_lang)
            elif src.kind == "pdf":
                resolved, title = key, storage.source_name(key)
                job["title"] = title
                html, failed, ocr_engine = _translate_pdf(model, key, title, progress, checkpoint, model_id, lang, src_lang)
            else:
                label = storage.slot_label(model) if model_id == base else f"{storage.slot_label(model)} + {model_id}"
                text = storage.text_path(key).read_text(encoding="utf-8") if src.kind == "text" else None
                extra = (
                    {"html_data": storage.html_path(key).read_bytes(), "fallback_title": storage.source_name(key)}
                    if src.kind == "html"
                    else {}
                )
                try:
                    resolved, title, html, failed = translator.run(
                        src,
                        model_id,
                        progress,
                        checkpoint=checkpoint,
                        retry_url=retry_url,
                        label=label,
                        lang=lang,
                        src_lang=src_lang,
                        text=text,
                        **extra,
                    )
                except translator.PdfFound as found:
                    pdfdoc.check(found.data)
                    storage.save_pdf(key, found.data)
                    resolved, title = key, pdfdoc.title(storage.pdf_path(key)) or found.url.rsplit("/", 1)[-1] or key
                    job.update(title=title, kind="pdf")
                    html, failed, ocr_engine = _translate_pdf(model, key, title, progress, checkpoint, model_id, lang, src_lang)

            out = storage.model_dir(model) / f"{resolved}.html"
            out.write_text(html, encoding="utf-8")
            meta = {
                "title": title,
                "url": storage.source_url(key),
                "model": model,
                "src_lang": src_lang,
                "translated_at": datetime.now().isoformat(timespec="seconds"),
                "blocks": job["total"],
                "failed": failed,
                "seconds": round(time.time() - t0),
            }
            if ocr_engine:
                meta["ocr_engine"] = ocr_engine
            out.with_suffix(".meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
            if not failed:
                checkpoint.unlink(missing_ok=True)
            job.update(stage="done", failed=failed, key_resolved=resolved, ocr_engine=ocr_engine)
            rate = job_rate(job)
            if rate:
                sec_per_block = 0.7 * sec_per_block + 0.3 * rate
        except Cancelled:
            with jobs_lock:
                if jobs.get(f"{model}/{key}") is job:
                    del jobs[f"{model}/{key}"]
        except PeparError as e:
            job.update(stage="error", message=str(e))
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            job.update(stage="error", message=f"예기치 못한 오류가 발생했습니다 ({type(e).__name__}). 서버 로그를 확인해 주세요.")
        llm.should_stop = lambda: False
        job["finished_at"] = time.time()
        save_failed()


def start_worker():
    global _worker_started
    if not _worker_started:
        load_failed()
        threading.Thread(target=_worker, daemon=True).start()
        _worker_started = True


def start_job(model: str, key: str, llm_model: str | None = None, src_lang: str = "auto"):
    with jobs_lock:
        job = jobs.get(f"{model}/{key}")
        if job and job["stage"] in ACTIVE:
            return
        base, lang = storage.split_slot(model)
        job = jobs[f"{model}/{key}"] = {
            "model": model,
            "key": key,
            "url": storage.source_url(key),
            "stage": "queued",
            "done": 0,
            "total": 0,
            "message": "",
            "queued_at": time.time(),
            "llm": llm_model or base,
            "lang": lang,
            "lang_name": llm.lang_name(lang),
            "src_lang": src_lang or llm.DEFAULT_SRC_LANG,
            "src_lang_name": llm.lang_name(src_lang or llm.DEFAULT_SRC_LANG),
            "custom_lang": lang not in llm.LANGS,
            "kind": storage.kind_of(key, (storage.CACHE / model / f"{key}.pages.json").exists()),
        }
        work.put(job)


def job_rate(job: dict) -> float | None:
    done_here = job["done"] - job.get("resumed", 0)
    if job.get("started") and done_here > 0:
        return (time.time() - job["started"]) / done_here
    return None


def job_eta(job: dict) -> int | None:
    if not job["total"]:
        return None
    rate = job_rate(job) or sec_per_block
    return round(rate * (job["total"] - job["done"]))


def job_view(job: dict) -> dict:
    data = {k: v for k, v in job.items() if k not in ("queued_at", "started", "finished_at")}
    if job["stage"] == "queued":
        ahead = [j for j in jobs.values() if j["stage"] in ACTIVE and j["queued_at"] < job["queued_at"]]
        etas = [job_eta(j) for j in ahead]
        data["ahead"] = len(ahead)
        data["wait"] = sum(e for e in etas if e is not None)
        data["wait_partial"] = any(e is None for e in etas)
    elif job["stage"] == "translating" and job_rate(job):
        data["eta"] = job_eta(job)
    return data


def list_jobs() -> list[dict]:
    now = time.time()
    return [
        job_view(j)
        for j in sorted(jobs.values(), key=lambda j: j["queued_at"])
        if j["stage"] in ACTIVE or (j["stage"] == "error" and now - j.get("finished_at", now) < FAILED_KEEP)
    ]


def cancel_or_dismiss(model: str, key: str) -> bool:
    with jobs_lock:
        job = jobs.get(f"{model}/{key}")
        if not job:
            return False
        if job["stage"] == "error":
            del jobs[f"{model}/{key}"]
            save_failed()
        else:
            job["cancel"] = True
            if job["stage"] == "queued":
                del jobs[f"{model}/{key}"]
            else:
                job["cancelling"] = True
    return True
