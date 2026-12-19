import io
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

from PIL import Image

from _app import pepar  # noqa: E402
import config  # noqa: E402
import layout  # noqa: E402
import llm  # noqa: E402
import ocr  # noqa: E402
import storage  # noqa: E402
from errors import PeparError  # noqa: E402


def make_png(w: int = 400, h: int = 200) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (255, 255, 255)).save(buf, "PNG")
    return buf.getvalue()


class FakeOCRServer:
    def __init__(self):
        self.mode = "ok"  # ok | low_conf | empty | kiosk
        self.calls = []
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/health":
                    body = json.dumps({
                        "ok": True,
                        "engine": "rapidocr-ppocrv5-test",
                        "supported_langs": ["en", "zh", "ja", "ko", "es", "fr", "de"],
                    }).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self):
                parsed = urlparse(self.path)
                q = parse_qs(parsed.query)
                lang = (q.get("lang") or ["auto"])[0]
                length = int(self.headers.get("Content-Length") or "0")
                _ = self.rfile.read(length)
                parent.calls.append(lang)
                if parent.mode == "kiosk":
                    payload = {
                        "w": 400,
                        "h": 200,
                        "items": [{"t": "Hello", "b": [20, 20, 100, 44], "s": 0.97}, {"t": "World", "b": [108, 21, 200, 44], "s": 0.96}],
                    }
                elif parent.mode == "low_conf":
                    payload = {
                        "width": 400,
                        "height": 200,
                        "lines": [{"text": "???", "box": [20, 20, 120, 45], "score": 0.42}],
                    }
                elif parent.mode == "empty":
                    payload = {"width": 400, "height": 200, "lines": []}
                else:
                    payload = {
                        "width": 400,
                        "height": 200,
                        "lines": [
                            {"text": "Hello", "box": [20, 20, 100, 44], "score": 0.98},
                            {"text": "World", "box": [108, 20, 200, 44], "score": 0.95},
                            {"text": "noise", "box": [10, 180, 30, 190], "score": 0.12},
                        ],
                    }
                body = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


class LayoutTest(unittest.TestCase):
    def test_merge_horizontal_joins_same_row_fragments(self):
        lines = [
            {"text": "Hello", "box": [0.05, 0.1, 0.25, 0.2]},
            {"text": "World", "box": [0.27, 0.1, 0.48, 0.2]},
            {"text": "Far", "box": [0.85, 0.1, 0.95, 0.2]},
        ]
        merged = layout.merge_horizontal(lines, 400, 200)
        self.assertEqual([m["text"] for m in merged], ["Hello World", "Far"])

    def test_parse_ocr_response_supports_standard_kiosk_and_polygons(self):
        std_labels, std_scores = ocr.parse_ocr_response(
            {
                "width": 1000,
                "height": 500,
                "lines": [
                    {"text": "Line 1", "box": [[100, 50], [300, 50], [300, 100], [100, 100]], "score": 0.95},
                    {"text": "Low", "box": [10, 10, 20, 20], "score": 0.1},
                ],
            },
            1000,
            500,
        )
        self.assertEqual(len(std_labels), 1)
        self.assertEqual(std_labels[0], {"text": "Line 1", "box": [0.1, 0.1, 0.3, 0.2]})
        self.assertEqual(std_scores, [0.95])

        kiosk_labels, _ = ocr.parse_ocr_response(
            {"w": 500, "h": 250, "items": [{"t": "메뉴", "b": [50, 25, 150, 75], "s": 0.9}]},
            500,
            250,
        )
        self.assertEqual(kiosk_labels, [{"text": "메뉴", "box": [0.1, 0.1, 0.3, 0.3]}])


class OCRRoutingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fake = FakeOCRServer()

    @classmethod
    def tearDownClass(cls):
        cls.fake.close()

    def setUp(self):
        self._saved = dict(config.settings)
        self._orig_list = llm.list_models
        self._orig_extract = ocr.extract
        self.fake.calls.clear()
        self.fake.mode = "ok"
        ocr.clear_health_cache()
        self.vlm_calls = []

        def fake_vlm_extract(model, img, src_lang="auto"):
            self.vlm_calls.append((model, src_lang))
            return [{"text": "VLM Text", "box": [0.1, 0.1, 0.5, 0.2]}]

        ocr.extract = fake_vlm_extract

    def tearDown(self):
        config.settings.clear()
        config.settings.update(self._saved)
        llm.list_models = self._orig_list
        ocr.extract = self._orig_extract
        ocr.clear_health_cache()

    def test_external_ocr_used_for_supported_lang_and_merges_fragments(self):
        config.settings["ocr_url"] = config.ocr_endpoint(self.fake.base)
        llm.list_models = lambda *a, **kw: [{"id": "txt", "loaded": True, "vision": False}]
        blocks, engine = ocr.read_image("txt", make_png(), lambda *a: None, src_lang="en", return_engine=True)
        self.assertEqual(self.fake.calls, ["en"])
        self.assertEqual(self.vlm_calls, [])
        self.assertEqual(engine, "rapidocr-ppocrv5-test")
        self.assertEqual(blocks[0]["text"], "Hello World")

    def test_kiosk_response_format_works_end_to_end(self):
        config.settings["ocr_url"] = config.ocr_endpoint(self.fake.base)
        self.fake.mode = "kiosk"
        blocks, _ = ocr.read_image("txt", make_png(), lambda *a: None, src_lang="ko", return_engine=True)
        self.assertEqual(blocks[0]["text"], "Hello World")

    def test_unsupported_source_lang_routes_to_vlm(self):
        config.settings["ocr_url"] = config.ocr_endpoint(self.fake.base)
        config.settings["ocr_fallback_model"] = "gemma4-12b"
        arabic = storage.remember_custom_lang("Arabic")
        blocks, engine = ocr.read_image("txt", make_png(), lambda *a: None, src_lang=arabic, return_engine=True)
        self.assertEqual(self.fake.calls, [])  # OCR 호출 생략
        self.assertEqual(self.vlm_calls, [("gemma4-12b", arabic)])
        self.assertIn("미지원 언어", engine)
        self.assertEqual(blocks[0]["text"], "VLM Text")

    def test_unsupported_source_lang_without_vision_raises_clear_error(self):
        config.settings["ocr_url"] = config.ocr_endpoint(self.fake.base)
        config.settings["ocr_fallback_model"] = ""
        llm.list_models = lambda *a, **kw: [{"id": "txt", "loaded": True, "vision": False}]
        thai = storage.remember_custom_lang("Thai")
        with self.assertRaises(PeparError) as cm:
            ocr.read_image("txt", make_png(), lambda *a: None, src_lang=thai, return_engine=True)
        self.assertIn("비전 모델", str(cm.exception))

    def test_auto_mode_low_confidence_falls_back_to_vlm(self):
        config.settings["ocr_url"] = config.ocr_endpoint(self.fake.base)
        config.settings["ocr_fallback_model"] = ""
        llm.list_models = lambda *a, **kw: [
            {"id": "txt", "loaded": True, "vision": False},
            {"id": "vlm-12b", "loaded": True, "vision": True},
        ]
        self.fake.mode = "low_conf"
        blocks, engine = ocr.read_image("txt", make_png(), lambda *a: None, src_lang="auto", return_engine=True)
        self.assertEqual(self.fake.calls, ["auto"])
        self.assertEqual(self.vlm_calls, [("vlm-12b", "auto")])
        self.assertIn("자동 전환", engine)
        self.assertEqual(blocks[0]["text"], "VLM Text")

    def test_upload_allows_text_only_model_when_ocr_configured(self):
        import jobs

        config.settings["ocr_url"] = config.ocr_endpoint(self.fake.base)
        llm.list_models = lambda *a, **kw: [{"id": "txt", "loaded": True, "vision": False}]
        started = []
        orig_start = jobs.start_job
        jobs.start_job = lambda model, key, llm_model=None, src_lang="auto": started.append((model, key, src_lang))
        try:
            r = pepar.app.test_client().post(
                "/upload",
                data={"model": "txt", "src_lang": "en", "lang": "ko", "image": (io.BytesIO(make_png()), "shot.png")},
                headers={"Accept": "application/json"},
            )
        finally:
            jobs.start_job = orig_start
        self.assertEqual(r.status_code, 200)
        self.assertIn("href", r.get_json())
        self.assertEqual(len(started), 1)
        self.assertEqual((started[0][0], started[0][2]), ("txt", "en"))

    def test_upload_blocks_unsupported_lang_when_no_vision_available(self):
        config.settings["ocr_url"] = config.ocr_endpoint(self.fake.base)
        config.settings["ocr_fallback_model"] = ""
        llm.list_models = lambda *a, **kw: [{"id": "txt", "loaded": True, "vision": False}]
        r = pepar.app.test_client().post(
            "/upload",
            data={"model": "txt", "src_lang": "other", "src_lang_text": "Arabic", "lang": "ko", "image": (io.BytesIO(make_png()), "shot.png")},
            headers={"Accept": "application/json"},
        )
        self.assertEqual(r.status_code, 400)
        self.assertIn("비전 모델", r.get_json()["error"])


if __name__ == "__main__":
    unittest.main()
