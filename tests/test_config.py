import importlib
import os
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pepar"))


def load(config: str | None = None, **env):
    import config as mod

    saved = {k: v for k, v in os.environ.items() if k.startswith("PEPAR_")}
    saved_base = dict(mod.base_settings)
    saved_settings = dict(mod.settings)
    for k in saved:
        del os.environ[k]
    tmp = tempfile.TemporaryDirectory()
    try:
        path = Path(tmp.name) / "config.toml"
        if config is not None:
            path.write_text(config, encoding="utf-8")
        os.environ["PEPAR_CONFIG"] = str(path)
        for k, v in env.items():
            os.environ[k] = v
        return dict(importlib.reload(mod).settings)
    finally:
        for k in [k for k in os.environ if k.startswith("PEPAR_")]:
            del os.environ[k]
        os.environ.update(saved)
        mod.base_settings.clear()
        mod.base_settings.update(saved_base)
        mod.settings.clear()
        mod.settings.update(saved_settings)
        tmp.cleanup()


class ConfigTest(unittest.TestCase):
    def test_shipped_config_matches_defaults(self):
        # 작업 폴더의 config.toml은 실제 설정일 수 있어 깃에 등록된 것을 읽는다
        import subprocess

        import config

        r = subprocess.run(["git", "show", ":config.toml"], cwd=ROOT, capture_output=True, text=True)
        if r.returncode:
            self.skipTest("깃 저장소가 아니다")
        self.assertEqual(tomllib.loads(r.stdout), config.DEFAULTS)

    def test_defaults_without_file(self):
        s = load()
        self.assertEqual(s["host"], ["127.0.0.1"])
        self.assertEqual(s["port"], 8000)
        self.assertEqual(s["ocr_url"], "")
        self.assertEqual(s["ocr_fallback_model"], "")
        self.assertTrue(s["cache_dir"].is_absolute())

    def test_partial_file_fills_defaults(self):
        s = load('host = ["127.0.0.1", "100.1.2.3"]')
        self.assertEqual(s["host"], ["127.0.0.1", "100.1.2.3"])
        self.assertEqual(s["port"], 8000)

    def test_env_overrides_file(self):
        s = load("port = 1111", PEPAR_PORT="2222", PEPAR_HOST="0.0.0.0, 127.0.0.1", PEPAR_OCR_URL="http://127.0.0.1:8780", PEPAR_OCR_FALLBACK_MODEL="gemma4-12b")
        self.assertEqual(s["port"], 2222)
        self.assertEqual(s["host"], ["0.0.0.0", "127.0.0.1"])
        self.assertEqual(s["ocr_url"], "http://127.0.0.1:8780/ocr")
        self.assertEqual(s["ocr_fallback_model"], "gemma4-12b")

    def test_llm_url_address_and_port_are_enough(self):
        self.assertEqual(load('llm_url = "http://127.0.0.1:8080"')["llm_url"], "http://127.0.0.1:8080/v1/chat/completions")
        self.assertEqual(load('llm_url = "http://h:9/v1/"')["llm_url"], "http://h:9/v1/chat/completions")
        full = "http://h:9/v1/chat/completions"
        self.assertEqual(load(f'llm_url = "{full}"')["llm_url"], full)
        self.assertEqual(load()["llm_url"], "http://127.0.0.1:8080/v1/chat/completions")

    def test_ocr_url_normalization(self):
        import config

        self.assertEqual(config.ocr_endpoint(""), "")
        self.assertEqual(config.ocr_endpoint("http://127.0.0.1:8780"), "http://127.0.0.1:8780/ocr")
        self.assertEqual(config.ocr_endpoint("http://127.0.0.1:8780/"), "http://127.0.0.1:8780/ocr")
        self.assertEqual(config.ocr_endpoint("http://127.0.0.1:8780/ocr"), "http://127.0.0.1:8780/ocr")
        self.assertEqual(config.ocr_endpoint("http://127.0.0.1:8780/api/v1/ocr"), "http://127.0.0.1:8780/api/v1/ocr")
        self.assertEqual(config.ocr_health_url("http://127.0.0.1:8780"), "http://127.0.0.1:8780/health")
        self.assertEqual(config.ocr_health_url("http://127.0.0.1:8780/api/ocr"), "http://127.0.0.1:8780/api/health")

    def test_directory_in_place_of_file_is_ignored(self):
        import io
        from contextlib import redirect_stderr
        import config as mod

        saved = os.environ.get("PEPAR_CONFIG")
        saved_base, saved_settings = dict(mod.base_settings), dict(mod.settings)
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "config.toml").mkdir()
            os.environ["PEPAR_CONFIG"] = str(Path(d) / "config.toml")
            err = io.StringIO()
            try:
                with redirect_stderr(err):
                    s = dict(importlib.reload(mod).settings)
            finally:
                if saved is None:
                    os.environ.pop("PEPAR_CONFIG", None)
                else:
                    os.environ["PEPAR_CONFIG"] = saved
                mod.base_settings.clear()
                mod.base_settings.update(saved_base)
                mod.settings.clear()
                mod.settings.update(saved_settings)
        self.assertEqual(s["port"], 8000)
        self.assertIn("directory", err.getvalue())

    def test_unknown_key_rejected(self):
        with self.assertRaises(SystemExit):
            load("prot = 1")

    def test_bad_number_rejected(self):
        with self.assertRaises(SystemExit):
            load('port = "abc"')

    def test_invalid_toml_rejected(self):
        with self.assertRaises(SystemExit):
            load("host = [")

    def test_password_from_file_and_env(self):
        self.assertEqual(load()["password"], "")
        self.assertEqual(load('password = "a"')["password"], "a")
        self.assertEqual(load('password = "a"', PEPAR_PASSWORD="b")["password"], "b")

    def test_booleans(self):
        s = load()
        self.assertEqual((s["allow_private_urls"], s["keep_scripts"]), (False, False))
        s = load("keep_scripts = true")
        self.assertEqual((s["allow_private_urls"], s["keep_scripts"]), (False, True))
        self.assertTrue(load(PEPAR_ALLOW_PRIVATE_URLS="true")["allow_private_urls"])
        self.assertFalse(load("keep_scripts = true", PEPAR_KEEP_SCRIPTS="0")["keep_scripts"])
        with self.assertRaises(SystemExit):
            load('keep_scripts = "yes"')

    def test_empty_host_rejected(self):
        with self.assertRaises(SystemExit):
            load("host = []")

    def test_absolute_cache_dir_kept(self):
        self.assertEqual(str(load('cache_dir = "/tmp/x"')["cache_dir"]), "/tmp/x")


class DefaultModelTest(unittest.TestCase):
    def test_prefers_loaded_model(self):
        import llm

        models = [{"id": "a", "loaded": False}, {"id": "b", "loaded": True}]
        self.assertEqual(llm.pick_default_model(models), "b")

    def test_falls_back_to_first(self):
        import llm

        self.assertEqual(llm.pick_default_model([{"id": "a", "loaded": False}, {"id": "b", "loaded": False}]), "a")

    def test_empty_list(self):
        import llm

        self.assertEqual(llm.pick_default_model([]), "")


if __name__ == "__main__":
    unittest.main()
