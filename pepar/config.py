"""설정: 기본값 → config.toml → PEPAR_* 환경 변수 → cache/settings.json."""

import ipaddress
import json
import os
import re
import sys
import threading
import tomllib
from pathlib import Path
from urllib.parse import urlparse

from errors import PeparError

ROOT = Path(__file__).resolve().parent.parent  # 레포 맨 위 (config.toml, cache/)

DEFAULTS = {
    "host": ["127.0.0.1"],
    "port": 8000,
    "llm_url": "http://127.0.0.1:8080",
    "ocr_url": "",
    "ocr_fallback_model": "",
    "cache_dir": "cache",
    "password": "",
    "trusted_proxies": [],
    "allow_private_urls": False,
    "keep_scripts": False,
}

EDITABLE_KEYS = ("llm_url", "ocr_url", "ocr_fallback_model", "allow_private_urls", "keep_scripts")
_MODEL_ID_RE = re.compile(r"^[\w.\-]+$")
_lock = threading.Lock()


def llm_endpoint(url: str) -> str:
    """llm_url은 주소와 포트만 적어도 된다: http://127.0.0.1:8080 → …/v1/chat/completions."""
    url = url.strip().rstrip("/")
    if not url:
        return ""
    if url.endswith("/chat/completions"):
        return url
    if not url.endswith("/v1"):
        url += "/v1"
    return url + "/chat/completions"


def llm_models_url(url: str) -> str:
    ep = llm_endpoint(url)
    return ep.rsplit("/chat/completions", 1)[0] + "/models" if ep else ""


def ocr_endpoint(url: str) -> str:
    """주소와 포트만 적어도 된다: http://127.0.0.1:8780 → …/ocr."""
    url = url.strip().rstrip("/")
    if not url:
        return ""
    parsed = urlparse(url)
    if parsed.path in ("", "/"):
        return url + "/ocr"
    return url


def ocr_health_url(url: str) -> str:
    ep = ocr_endpoint(url)
    if not ep:
        return ""
    parsed = urlparse(ep)
    base = f"{parsed.scheme}://{parsed.netloc}"
    if parsed.path.endswith("/ocr"):
        prefix = parsed.path[: -len("/ocr")]
        return base + prefix + "/health"
    return base + "/health"


def _check_http_url(url: str, label: str, allow_empty: bool = False) -> str:
    url = str(url).strip()
    if not url:
        if allow_empty:
            return ""
        raise PeparError(f"{label} 주소를 입력해 주세요.")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise PeparError(f"{label} 주소 형식이 올바르지 않습니다 (http:// 또는 https://로 시작해야 합니다).")
    return url


def _load_base() -> dict:
    path = Path(os.environ.get("PEPAR_CONFIG", ROOT / "config.toml"))
    cfg = dict(DEFAULTS)
    if path.is_dir():
        print(
            f"Ignoring {path}: it is a directory, not a file (Docker creates one when a mounted file is missing). "
            "Remove it (rmdir config.toml) and restore the file (git checkout config.toml).",
            file=sys.stderr,
            flush=True,
        )
    elif path.exists():
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise SystemExit(f"Cannot read config file ({path}): {e}") from e
        unknown = set(data) - set(DEFAULTS)
        if unknown:
            raise SystemExit(f"Unknown keys in config file ({path}): {', '.join(sorted(unknown))}")
        cfg.update(data)

    env = os.environ.get
    for env_key, cfg_key in (
        ("PEPAR_HOST", "host"),
        ("PEPAR_PORT", "port"),
        ("PEPAR_LLM_URL", "llm_url"),
        ("PEPAR_OCR_URL", "ocr_url"),
        ("PEPAR_OCR_FALLBACK_MODEL", "ocr_fallback_model"),
        ("PEPAR_CACHE_DIR", "cache_dir"),
        ("PEPAR_TRUSTED_PROXIES", "trusted_proxies"),
        ("PEPAR_PASSWORD", "password"),
    ):
        val = env(env_key)
        if val is not None and val != "":
            cfg[cfg_key] = val
    for key in ("allow_private_urls", "keep_scripts"):
        if env(f"PEPAR_{key.upper()}"):
            cfg[key] = env(f"PEPAR_{key.upper()}").lower() in ("1", "true", "yes", "on")
        elif not isinstance(cfg[key], bool):
            raise SystemExit(f"{key} must be true or false.")

    if isinstance(cfg["host"], str):
        cfg["host"] = cfg["host"].split(",")
    cfg["host"] = [h.strip() for h in cfg["host"] if h.strip()]
    try:
        cfg["port"] = int(cfg["port"])
    except (TypeError, ValueError) as e:
        raise SystemExit(f"port must be a number: {e}") from e
    cfg["password"] = str(cfg["password"])
    if isinstance(cfg["trusted_proxies"], str):
        cfg["trusted_proxies"] = cfg["trusted_proxies"].split(",")
    try:
        cfg["trusted_proxies"] = [
            str(ipaddress.ip_network(p.strip(), strict=False))
            for p in cfg["trusted_proxies"]
            if p.strip()
        ]
    except (TypeError, ValueError) as e:
        raise SystemExit(f"trusted_proxies must be IP addresses or CIDR ranges: {e}") from e
    if not cfg["host"]:
        raise SystemExit("host must not be empty.")
    cache = Path(cfg["cache_dir"]).expanduser()
    cfg["cache_dir"] = cache if cache.is_absolute() else ROOT / cache
    cfg["llm_url"] = llm_endpoint(str(cfg["llm_url"]))
    cfg["ocr_url"] = ocr_endpoint(str(cfg["ocr_url"]))
    cfg["ocr_fallback_model"] = str(cfg["ocr_fallback_model"]).strip()
    return cfg


_loaded_base = _load_base()
if "base_settings" in globals():
    base_settings.clear()
    base_settings.update(_loaded_base)
else:
    base_settings = dict(_loaded_base)

if "settings" in globals():
    settings.clear()
    settings.update(base_settings)
else:
    settings = dict(base_settings)


def runtime_path() -> Path:
    return settings["cache_dir"] / "settings.json"


def _validate_updates(updates: dict) -> dict:
    unknown = set(updates) - set(EDITABLE_KEYS)
    if unknown:
        raise PeparError(f"변경할 수 없는 설정 항목입니다: {', '.join(sorted(unknown))}")
    cleaned = {}
    if "llm_url" in updates:
        cleaned["llm_url"] = llm_endpoint(_check_http_url(updates["llm_url"], "LLM 서버", allow_empty=False))
    if "ocr_url" in updates:
        raw_ocr = _check_http_url(updates["ocr_url"], "OCR 서버", allow_empty=True)
        cleaned["ocr_url"] = ocr_endpoint(raw_ocr) if raw_ocr else ""
    if "ocr_fallback_model" in updates:
        m = str(updates["ocr_fallback_model"]).strip()
        if m and not _MODEL_ID_RE.match(m):
            raise PeparError("OCR 폴백 모델 이름이 올바르지 않습니다.")
        cleaned["ocr_fallback_model"] = m
    for key in ("allow_private_urls", "keep_scripts"):
        if key in updates:
            if not isinstance(updates[key], bool):
                raise PeparError(f"{key} 값은 참/거짓(boolean)이어야 합니다.")
            cleaned[key] = updates[key]
    return cleaned


def load_runtime() -> dict:
    """cache/settings.json에 저장된 런타임 오버라이드를 읽어 settings에 반영한다."""
    with _lock:
        path = runtime_path()
        overrides = {}
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    overrides = _validate_updates({k: v for k, v in raw.items() if k in EDITABLE_KEYS})
            except (OSError, ValueError, PeparError) as e:
                print(f"[pepar] 런타임 설정 파일({path}) 무시됨: {e}", file=sys.stderr, flush=True)
                overrides = {}
        settings.clear()
        settings.update(base_settings)
        settings.update(overrides)
        return dict(overrides)


def update_runtime(updates: dict) -> dict:
    """웹 설정 페이지에서 전달된 항목을 검증·저장하고 즉시 반영한다."""
    cleaned = _validate_updates(updates)
    with _lock:
        path = runtime_path()
        current = {}
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    current = {k: v for k, v in raw.items() if k in EDITABLE_KEYS}
            except (OSError, ValueError):
                current = {}
        current.update(cleaned)
        stored = {k: v for k, v in current.items() if base_settings.get(k) != v}
        path.parent.mkdir(parents=True, exist_ok=True)
        if stored:
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(stored, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(path)
        else:
            path.unlink(missing_ok=True)
        settings.clear()
        settings.update(base_settings)
        settings.update(stored)
        return public_snapshot()


def reset_runtime() -> dict:
    """런타임 오버라이드를 모두 지우고 config.toml / 환경 변수 값으로 되돌린다."""
    with _lock:
        runtime_path().unlink(missing_ok=True)
        settings.clear()
        settings.update(base_settings)
        return public_snapshot()


def public_snapshot() -> dict:
    """UI에 노출해도 안전한 현재 설정 스냅샷 (비밀번호 제외)."""
    overridden = [k for k in EDITABLE_KEYS if settings.get(k) != base_settings.get(k)]
    return {
        "llm_url": settings["llm_url"],
        "ocr_url": settings["ocr_url"],
        "ocr_fallback_model": settings["ocr_fallback_model"],
        "allow_private_urls": settings["allow_private_urls"],
        "keep_scripts": settings["keep_scripts"],
        "overridden": overridden,
        "base": {k: base_settings[k] for k in EDITABLE_KEYS},
        "readonly": {
            "host": settings["host"],
            "port": settings["port"],
            "cache_dir": str(settings["cache_dir"]),
            "auth_enabled": bool(settings["password"]),
            "trusted_proxies": settings["trusted_proxies"],
        },
    }


def get(key: str):
    return settings[key]
