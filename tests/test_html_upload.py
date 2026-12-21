"""브라우저 저장 HTML / MHTML 파일 직접 업로드 및 번역 테스트."""

import base64
import io
import unittest
from unittest.mock import patch

from tests._app import pepar

import jobs as jobq
import llm
import storage
import translator
from errors import PeparError


SAMPLE_HTML = (
    b"<!doctype html>\n"
    b"<!-- saved from url=(0033)https://example.com/posts/intro -->\n"
    b"<html><head><title>Saved Article</title>"
    b'<meta http-equiv="Content-Security-Policy" content="default-src \'none\'">'
    b"<script>alert('xss')</script></head>"
    b'<body><main><h1>Welcome to Local Translation</h1>'
    b'<p onclick="evil()">This paragraph has an <a href="/docs/guide">internal link</a> and <a href="javascript:alert(1)">bad link</a>.</p>'
    b'<img src="/img/diagram.png" alt="fig">'
    b"</main></body></html>"
)


def make_sample_mhtml() -> bytes:
    png_1x1 = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
    )
    png_b64 = base64.b64encode(png_1x1).decode("ascii")
    return (
        "From: <Saved by Blink>\r\n"
        "Snapshot-Content-Location: https://protected.example/article\r\n"
        "Subject: Protected Page\r\n"
        "MIME-Version: 1.0\r\n"
        'Content-Type: multipart/related; boundary="----BOUNDARY"\r\n'
        "\r\n"
        "------BOUNDARY\r\n"
        "Content-Type: text/html; charset=utf-8\r\n"
        "Content-Location: https://protected.example/article\r\n"
        "\r\n"
        '<!doctype html><html><head><title>Protected Page</title><link rel="stylesheet" href="https://protected.example/style.css"></head>'
        '<body><article><p>Cloudflare blocked page saved locally.</p><img src="https://protected.example/pic.png"></article></body></html>\r\n'
        "------BOUNDARY\r\n"
        "Content-Type: text/css; charset=utf-8\r\n"
        "Content-Location: https://protected.example/style.css\r\n"
        "\r\n"
        "body { color: #222; }\r\n"
        "------BOUNDARY\r\n"
        "Content-Type: image/png\r\n"
        "Content-Transfer-Encoding: base64\r\n"
        "Content-Location: https://protected.example/pic.png\r\n"
        "\r\n"
        f"{png_b64}\r\n"
        "------BOUNDARY--\r\n"
    ).encode("utf-8")


class HtmlFileParsingTests(unittest.TestCase):
    def test_check_html_rejects_empty_binary_and_plain_text(self):
        for bad in (b"", b"   \n", b"\x89PNG\r\n\x1a\n1234", b"hello\x00world", b"just plain text without tags"):
            with self.assertRaises(PeparError):
                translator.check_html(bad)

    def test_load_html_strips_scripts_handlers_and_uses_saved_from_base(self):
        key = translator.html_key(SAMPLE_HTML)
        src = storage.Source("html", key, f"/html/{key}")
        doc = translator.load_html_file(src, SAMPLE_HTML, fallback_title="fallback.html", keep_scripts=False)
        self.assertEqual(doc.title, "Saved Article")
        self.assertEqual(doc.base_url, "https://example.com/posts/intro")
        self.assertEqual(len(doc.items), 2)

        built = translator.build(doc, {0: "로컬 번역 환영", 1: "이 문단은 <t0>내부 링크</t0>와 <t1>나쁜 링크</t1>를 포함한다."}, "m", "/")
        self.assertNotIn("alert('xss')", built)
        self.assertNotIn("onclick", built)
        self.assertNotIn("javascript:alert", built)
        self.assertIn('src="https://example.com/img/diagram.png"', built)
        self.assertIn('href="https://example.com/docs/guide"', built)
        self.assertIn(f'href="/html/{key}"', built)
        self.assertIn("원본 HTML", built)

    def test_load_html_offline_singlefile_keeps_data_uri_and_filename_fallback(self):
        raw = b'<html><body><p>Offline paragraph with inline image.</p><img src="data:image/png;base64,AAAA"></body></html>'
        key = translator.html_key(raw)
        src = storage.Source("html", key, f"/html/{key}")
        doc = translator.load_html_file(src, raw, fallback_title="my_saved_note.html", keep_scripts=False)
        self.assertEqual(doc.title, "my_saved_note")
        self.assertEqual(doc.base_url, "")
        built = translator.build(doc, {0: "오프라인 문단"}, "m", "/")
        self.assertIn('src="data:image/png;base64,AAAA"', built)

    def test_load_mhtml_unpacks_html_inlines_css_and_images(self):
        raw = make_sample_mhtml()
        self.assertTrue(translator.is_mhtml(raw))
        key = translator.html_key(raw)
        src = storage.Source("html", key, f"/html/{key}")
        doc = translator.load_html_file(src, raw, fallback_title="saved.mhtml", keep_scripts=False)
        self.assertEqual(doc.title, "Protected Page")
        self.assertEqual(doc.base_url, "https://protected.example/article")
        self.assertEqual(len(doc.items), 1)
        built = translator.build(doc, {0: "로컬에 저장된 보호 페이지."}, "m", "/")
        self.assertIn("body { color: #222; }", built)
        self.assertIn("data:image/png;base64,", built)

    def test_load_html_arxiv_saved_page_uses_arxiv_rules(self):
        raw = (
            b'<html><head><title>Paper</title></head><body>'
            b'<article class="ltx_document">'
            b'<h1 class="ltx_title_document">Attention Paper</h1>'
            b'<div class="ltx_abstract"><p class="ltx_p">Abstract text here.</p></div>'
            b'<section class="ltx_bibliography"><p class="ltx_p">Ref [1] skipped.</p></section>'
            b"</article></body></html>"
        )
        key = translator.html_key(raw)
        src = storage.Source("html", key, f"/html/{key}")
        doc = translator.load_html_file(src, raw, keep_scripts=False)
        self.assertEqual(doc.title, "Attention Paper")
        texts = [it["text"] for it in doc.items]
        self.assertTrue(any("Abstract text here" in t for t in texts))
        self.assertFalse(any("Ref [1]" in t for t in texts))


class HtmlUploadEndpointTests(unittest.TestCase):
    def setUp(self):
        self.client = pepar.app.test_client()

    def test_upload_html_serves_sandboxed_and_deletes_cleanly(self):
        with patch.object(jobq, "start_job") as start_job:
            r = self.client.post(
                "/upload",
                data={"model": "gemma4-12b", "html": (io.BytesIO(SAMPLE_HTML), "saved_page.html")},
                content_type="multipart/form-data",
                headers={"Accept": "application/json"},
            )
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        key = body["key"]
        self.assertTrue(key.startswith("h-"))
        start_job.assert_called_once()
        self.assertTrue(storage.html_path(key).exists())
        self.assertEqual(storage.where_of(key, f"/html/{key}"), "HTML 파일")
        self.assertEqual(storage.kind_of(key), "doc")

        # Raw uploaded HTML must be served with sandbox CSP
        raw_resp = self.client.get(f"/html/{key}")
        self.assertEqual(raw_resp.status_code, 200)
        self.assertEqual(raw_resp.headers.get("Content-Security-Policy"), "sandbox")

        # End-to-end translator.run with mocked LLM
        src = storage.source_for(key)
        self.assertIsNotNone(src)
        with patch.object(llm, "translate_batch", side_effect=lambda model, sys_p, items, idxs: {i: f"번역-{i}" for i in idxs}):
            resolved, title, html_out, failed = translator.run(
                src,
                "gemma4-12b",
                html_data=storage.html_path(key).read_bytes(),
                fallback_title=storage.source_name(key),
            )
        self.assertEqual(resolved, key)
        self.assertEqual(title, "Saved Article")
        self.assertEqual(failed, 0)
        self.assertIn("번역-0", html_out)
        self.assertIn("원본 HTML", html_out)

        # Write translated output then delete_doc should remove both output and raw upload
        out = storage.model_dir("gemma4-12b") / f"{key}.html"
        out.write_text(html_out, encoding="utf-8")
        storage.delete_doc("gemma4-12b", key)
        self.assertFalse(out.exists())
        self.assertFalse(storage.html_path(key).exists())

    def test_upload_mhtml_endpoint(self):
        raw = make_sample_mhtml()
        with patch.object(jobq, "start_job") as start_job:
            r = self.client.post(
                "/upload",
                data={"model": "gemma4-12b", "html": (io.BytesIO(raw), "blocked.mhtml")},
                content_type="multipart/form-data",
                headers={"Accept": "application/json"},
            )
        self.assertEqual(r.status_code, 200)
        key = r.get_json()["key"]
        self.assertTrue(key.startswith("h-"))
        start_job.assert_called_once()
        raw_resp = self.client.get(f"/html/{key}")
        self.assertEqual(raw_resp.status_code, 200)
        self.assertEqual(raw_resp.headers.get("Content-Security-Policy"), "sandbox")
        storage.html_path(key).unlink(missing_ok=True)

    def test_upload_rejects_invalid_html_file(self):
        r = self.client.post(
            "/upload",
            data={"model": "gemma4-12b", "html": (io.BytesIO(b"no html tags here"), "bad.html")},
            content_type="multipart/form-data",
            headers={"Accept": "application/json"},
        )
        self.assertEqual(r.status_code, 400)
        self.assertIn("HTML", r.get_json()["error"])


if __name__ == "__main__":
    unittest.main()
