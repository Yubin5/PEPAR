"""비밀번호 인증, 서버 측 세션 저장소, 신뢰 프록시 기반 IP 잠금."""

import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import threading
import time
from pathlib import Path

from flask import jsonify, redirect, render_template, request, url_for

import config

LOGIN_FAILS = 5
LOGIN_WINDOW = 15 * 60
SESSION_LIFETIME = 30 * 86400
OPEN_ENDPOINTS = ("login", "logout", "icon")

PASSWORD = config.settings["password"]
TRUSTED_PROXIES = [ipaddress.ip_network(p) for p in config.settings["trusted_proxies"]]
SESSIONS: Path = config.settings["cache_dir"] / "sessions.json"

failed_logins: dict[str, list[float]] = {}
login_lock = threading.Lock()
sessions_lock = threading.Lock()
_sessions: dict | None = None


def from_trusted_proxy() -> bool:
    try:
        peer = ipaddress.ip_address(request.remote_addr or "")
    except ValueError:
        return False
    return any(peer in net for net in TRUSTED_PROXIES)


def client_ip() -> str:
    """신뢰하는 프록시(Cloudflare Tunnel 등)가 보낸 CF-Connecting-IP만 믿는다. IPv6는 /64 단위로 묶는다."""
    ip = request.remote_addr or ""
    if from_trusted_proxy():
        ip = request.headers.get("CF-Connecting-IP", "").strip() or ip
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return request.remote_addr or ""
    return str(ipaddress.ip_network(f"{addr}/64", strict=False)) if addr.version == 6 else str(addr)


def _sessions_state() -> dict:
    """세션 저장소. 비밀번호가 바뀌었으면 기존 세션을 모두 버린다. 호출 시 sessions_lock을 잡고 있어야 한다."""
    global _sessions
    if _sessions is None:
        try:
            _sessions = json.loads(SESSIONS.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            _sessions = {}
        _sessions.setdefault("secret", secrets.token_hex(32))
    fp = hmac.new(_sessions["secret"].encode(), PASSWORD.encode(), "sha256").hexdigest()
    if _sessions.get("fp") != fp:
        _sessions.update(fp=fp, sessions={})
    return _sessions


def _save_sessions():
    SESSIONS.parent.mkdir(parents=True, exist_ok=True)
    tmp = SESSIONS.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(_sessions, f)
    os.replace(tmp, SESSIONS)


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def start_session() -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    with sessions_lock:
        state = _sessions_state()
        live = {h: exp for h, exp in state["sessions"].items() if exp > now}
        state["sessions"] = dict(sorted(live.items(), key=lambda kv: kv[1])[-199:])
        state["sessions"][_digest(token)] = now + SESSION_LIFETIME
        _save_sessions()
    return token


def end_session(token: str):
    with sessions_lock:
        if _sessions_state()["sessions"].pop(_digest(token), None) is not None:
            _save_sessions()


def logged_in() -> bool:
    token = request.cookies.get("pepar_auth", "")
    if not token:
        return False
    with sessions_lock:
        return _sessions_state()["sessions"].get(_digest(token), 0) > time.time()


def lockout_seconds(ip: str) -> int:
    now = time.time()
    with login_lock:
        recent = [t for t in failed_logins.get(ip, []) if now - t < LOGIN_WINDOW]
        if recent:
            failed_logins[ip] = recent
        else:
            failed_logins.pop(ip, None)
        return int(recent[0] + LOGIN_WINDOW - now) + 1 if len(recent) >= LOGIN_FAILS else 0


def safe_next(path: str) -> str:
    return path if path.startswith("/") and not path.startswith("//") and "\\" not in path else "/"


def register(app):
    """Flask 앱에 로그인 필터와 /login, /logout 라우트를 등록한다."""

    @app.before_request
    def require_login():
        if not PASSWORD or request.endpoint in OPEN_ENDPOINTS or logged_in():
            return None
        if request.path.startswith("/api/"):
            return jsonify(error="로그인이 필요합니다."), 401
        return redirect(url_for("login", next=request.full_path.rstrip("?")))

    @app.after_request
    def no_shared_cache(resp):
        if PASSWORD:
            resp.headers["Cache-Control"] = "private, no-store"
        return resp

    @app.route("/login", methods=["GET", "POST"])
    def login():
        nxt = safe_next(request.values.get("next", ""))
        if not PASSWORD or (request.method == "GET" and logged_in()):
            return redirect(nxt)
        if request.method == "GET":
            return render_template("login.html", error="", next=nxt)
        ip = client_ip()
        wait = lockout_seconds(ip)
        if wait:
            return render_template("login.html", error=f"시도가 너무 많습니다. {wait // 60 + 1}분 뒤에 다시 시도하세요.", next=nxt), 429
        if hmac.compare_digest(request.form.get("password", "").encode(), PASSWORD.encode()):
            failed_logins.pop(ip, None)
            resp = redirect(nxt)
            forwarded_https = (
                request.headers.get("X-Forwarded-Proto", "").lower() == "https"
                or '"https"' in request.headers.get("CF-Visitor", "")
            )
            secure = request.is_secure or (from_trusted_proxy() and forwarded_https)
            resp.set_cookie(
                "pepar_auth",
                start_session(),
                max_age=SESSION_LIFETIME,
                httponly=True,
                samesite="Strict",
                secure=secure,
            )
            return resp
        with login_lock:
            failed_logins.setdefault(ip, []).append(time.time())
        time.sleep(1)
        return render_template("login.html", error="비밀번호가 틀렸습니다.", next=nxt), 401

    @app.get("/logout")
    def logout():
        end_session(request.cookies.get("pepar_auth", ""))
        resp = redirect(url_for("login"))
        resp.delete_cookie("pepar_auth")
        return resp
