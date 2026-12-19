import json
import unittest

from _app import pepar  # noqa: E402
import config  # noqa: E402
import llm  # noqa: E402
import ocr  # noqa: E402


class SettingsTest(unittest.TestCase):
    def setUp(self):
        self.client = pepar.app.test_client()
        self._saved_base = dict(config.base_settings)
        self._saved_settings = dict(config.settings)
        self._orig_list = llm.list_models
        self._orig_probe = ocr.probe_ocr
        config.reset_runtime()

    def tearDown(self):
        config.runtime_path().unlink(missing_ok=True)
        config.base_settings.clear()
        config.base_settings.update(self._saved_base)
        config.settings.clear()
        config.settings.update(self._saved_settings)
        llm.list_models = self._orig_list
        ocr.probe_ocr = self._orig_probe

    def test_settings_page_and_api_get(self):
        ocr.probe_ocr = lambda *a, **kw: {"ok": False, "configured": False, "url": "", "engine": "", "supported_langs": []}
        llm.list_models = lambda *a, **kw: [{"id": "gemma4-12b", "loaded": True, "vision": True}]
        r = self.client.get("/settings")
        self.assertEqual(r.status_code, 200)
        self.assertIn("외부 OCR 서버", r.get_data(as_text=True))

        api = self.client.get("/api/settings").get_json()
        self.assertIn("llm_url", api)
        self.assertIn("ocr_url", api)
        self.assertNotIn("password", api)
        self.assertNotIn("password", api["readonly"])

    def test_update_persists_and_reloads_and_resets(self):
        ocr.probe_ocr = lambda *a, **kw: {"ok": True, "configured": True, "url": "http://127.0.0.1:8780/ocr", "engine": "rapidocr"}
        r = self.client.post(
            "/api/settings",
            json={
                "llm_url": "http://127.0.0.1:9090",
                "ocr_url": "http://127.0.0.1:8780",
                "ocr_fallback_model": "gemma4-12b",
                "allow_private_urls": True,
                "keep_scripts": True,
            },
        )
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertEqual(data["llm_url"], "http://127.0.0.1:9090/v1/chat/completions")
        self.assertEqual(data["ocr_url"], "http://127.0.0.1:8780/ocr")
        self.assertEqual(data["ocr_fallback_model"], "gemma4-12b")
        self.assertTrue(data["allow_private_urls"])
        self.assertTrue(data["keep_scripts"])

        # 파일에 영속 저장되고 load_runtime으로 복원되는지 검증
        saved = json.loads(config.runtime_path().read_text(encoding="utf-8"))
        self.assertEqual(saved["ocr_url"], "http://127.0.0.1:8780/ocr")
        config.settings["ocr_url"] = ""
        config.load_runtime()
        self.assertEqual(config.settings["ocr_url"], "http://127.0.0.1:8780/ocr")

        # 초기화
        r2 = self.client.post("/api/settings/reset")
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(config.settings["ocr_url"], config.base_settings["ocr_url"])
        self.assertFalse(config.runtime_path().exists())

    def test_invalid_settings_rejected(self):
        for payload in (
            {"llm_url": "ftp://bad"},
            {"llm_url": ""},
            {"ocr_url": "not-a-url"},
            {"ocr_fallback_model": "../evil"},
            {"allow_private_urls": "yes"},
            {"password": "hacked"},
        ):
            r = self.client.post("/api/settings", json=payload)
            self.assertEqual(r.status_code, 400, payload)
            self.assertIn("error", r.get_json())

    def test_connection_test_endpoint(self):
        llm.list_models = lambda url=None: [{"id": "m1", "loaded": True, "vision": True}]
        r = self.client.post("/api/settings/test", json={"kind": "llm", "url": "http://127.0.0.1:9090"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["ok"])
        self.assertEqual(r.get_json()["count"], 1)

        ocr.probe_ocr = lambda url=None, fresh=False: {"ok": True, "engine": "rapidocr", "supported_langs": ["en", "ko"]}
        r2 = self.client.post("/api/settings/test", json={"kind": "ocr", "url": "http://127.0.0.1:8780"})
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(r2.get_json()["ok"])

        r3 = self.client.post("/api/settings/test", json={"kind": "ocr", "url": ""})
        self.assertEqual(r3.status_code, 200)
        self.assertFalse(r3.get_json()["configured"])


if __name__ == "__main__":
    unittest.main()
