from __future__ import annotations

import io
import logging
import os
import secrets
import string
import tempfile
import threading
import time
import wave
from collections import defaultdict
from datetime import timedelta
from functools import wraps
from pathlib import Path
from typing import Any, Callable

from flask import Flask, abort, flash, jsonify, redirect, render_template, request, session, url_for

from .api import ApiError, OpenAICompatibleClient
from .asr import create_asr_client
from .config import Config
from .cloud115 import Cloud115Manager
from .utils import human_size, is_relative_to
from .web_jobs import JobManager
from .web_logs import LogBuffer
from .web_settings import SettingsStore
from .web_worker import Worker

log = logging.getLogger(__name__)


def _safe_next(value: str | None) -> str:
    if value and value.startswith("/") and not value.startswith("//"):
        return value
    return "/"


def _json_error(message: str, status: int = 400) -> tuple[Any, int]:
    return jsonify({"ok": False, "error": message}), status


def _probe_llm(*, base_url: str, api_key: str, model: str, timeout: int) -> str:
    client = OpenAICompatibleClient(
        base_url=base_url,
        api_key=api_key,
        timeout=timeout,
        retries=0,
    )
    try:
        return client.chat(
            [{"role": "user", "content": "只回复 OK，不要输出其他内容。"}],
            model=model,
            temperature=0,
            max_tokens=32,
            json_mode=False,
        )
    finally:
        client.close()


def _secure_equal(left: str, right: str) -> bool:
    return secrets.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def _browse_roots() -> list[Path]:
    configured = os.environ.get("FS_BROWSE_ROOTS", "").strip()
    if configured:
        roots = []
        for item in configured.split(","):
            item = item.strip()
            if item:
                roots.append(Path(item).expanduser())
        if roots:
            return roots
    if os.name == "nt":
        drives = [
            Path(f"{letter}:\\")
            for letter in string.ascii_uppercase
            if Path(f"{letter}:\\").exists()
        ]
        return drives or [Path("C:\\")]
    return [Path("/")]


def create_app(config: Config, *, start_worker: bool = True) -> Flask:
    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.secret_key = config.web_secret_key or secrets.token_hex(32)
    app.permanent_session_lifetime = timedelta(hours=config.web_session_hours)
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=config.web_cookie_secure,
        MAX_CONTENT_LENGTH=1024 * 1024,
        SEND_FILE_MAX_AGE_DEFAULT=0,
    )

    store = SettingsStore(config.state_dir, fallback_config=config)
    settings_error = ""
    try:
        effective_config = store.effective_config()
    except Exception as exc:
        settings_error = f"Web 设置无效，暂时使用环境变量配置：{exc}"
        effective_config = config

    jobs = JobManager(config.state_dir)
    worker = Worker(effective_config, jobs)
    cloud115 = Cloud115Manager(effective_config)
    cloud115.start()
    logs = LogBuffer()
    logs.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S"))
    package_logger = logging.getLogger("subtitle_pipeline")
    package_logger.addHandler(logs)
    package_logger.setLevel(logging.DEBUG if config.log_level == "DEBUG" else logging.INFO)

    app.extensions["subtitle"] = {
        "store": store,
        "jobs": jobs,
        "worker": worker,
        "logs": logs,
        "cloud115": cloud115,
        "settings_error": settings_error,
    }
    if start_worker:
        worker.start()

    login_failures: dict[str, list[float]] = defaultdict(list)
    login_lock = threading.Lock()

    def is_api_request() -> bool:
        return request.path.startswith("/api/")

    def login_required(view: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(view)
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            if not session.get("user"):
                if is_api_request():
                    return jsonify({"ok": False, "error": "未登录"}), 401
                return redirect(url_for("login", next=request.full_path.rstrip("?")))
            return view(*args, **kwargs)

        return wrapped

    def csrf_ok() -> bool:
        expected = session.get("csrf", "")
        supplied = request.headers.get("X-CSRF-Token") or request.form.get("_csrf", "")
        return bool(expected and supplied and secrets.compare_digest(expected, supplied))

    @app.before_request
    def ensure_csrf() -> Any:
        if "csrf" not in session:
            session["csrf"] = secrets.token_hex(24)
        if request.method in {"POST", "PUT", "PATCH", "DELETE"} and request.endpoint not in {
            "healthz",
        }:
            if not csrf_ok():
                if is_api_request():
                    return _json_error("CSRF 校验失败，请刷新页面后重试", 403)
                abort(403)
        return None

    @app.after_request
    def security_headers(response: Any) -> Any:
        if response.mimetype == "text/html":
            response.headers["Cache-Control"] = "no-store"
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; "
            "base-uri 'self'; form-action 'self'",
        )
        return response

    @app.context_processor
    def inject_globals() -> dict[str, Any]:
        return {
            "csrf_token": session.get("csrf", ""),
            "current_user": session.get("user", ""),
        }

    @app.template_filter("fmt_size")
    def fmt_size(value: Any) -> str:
        try:
            return human_size(int(value))
        except (TypeError, ValueError):
            return "-"

    @app.template_filter("fmt_time")
    def fmt_time(value: Any) -> str:
        try:
            return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(value)))
        except (TypeError, ValueError, OSError):
            return "-"

    @app.get("/login")
    def login() -> Any:
        if session.get("user"):
            return redirect(url_for("dashboard"))
        return render_template("login.html", next_url=_safe_next(request.args.get("next")))

    @app.post("/login")
    def login_post() -> Any:
        remote = request.remote_addr or "unknown"
        now = time.time()
        with login_lock:
            attempts = [stamp for stamp in login_failures[remote] if now - stamp < 900]
            login_failures[remote] = attempts
            if len(attempts) >= 5:
                return render_template(
                    "login.html",
                    error="尝试次数过多，请 15 分钟后再试。",
                    next_url=_safe_next(request.form.get("next")),
                ), 429

        username = request.form.get("username", "")
        password = request.form.get("password", "")
        password_ok = bool(config.web_password) and _secure_equal(
            password, config.web_password
        )
        if _secure_equal(username, config.web_username) and password_ok:
            with login_lock:
                login_failures.pop(remote, None)
            session.clear()
            session.permanent = True
            session["user"] = username
            session["csrf"] = secrets.token_hex(24)
            return redirect(_safe_next(request.form.get("next")))

        with login_lock:
            login_failures[remote].append(now)
        return render_template(
            "login.html",
            error="用户名或密码错误。",
            next_url=_safe_next(request.form.get("next")),
        ), 401

    @app.post("/logout")
    @login_required
    def logout() -> Any:
        session.clear()
        return redirect(url_for("login"))

    @app.get("/")
    @login_required
    def dashboard() -> Any:
        return render_template(
            "dashboard.html",
            settings=store.public(),
            status=worker.status(),
            settings_error=settings_error,
        )

    @app.get("/settings")
    @login_required
    def settings_page() -> Any:
        return render_template(
            "settings.html",
            settings=store.public(),
            settings_error=settings_error,
        )

    @app.get("/cloud")
    @app.get("/cloud115")
    @login_required
    def cloud115_page() -> Any:
        return render_template(
            "cloud115.html",
            settings=store.public(),
            settings_error=settings_error,
        )

    @app.get("/api/status")
    @login_required
    def api_status() -> Any:
        payload = worker.status()
        payload["settings"] = store.public()
        payload["settings_error"] = settings_error
        return jsonify({"ok": True, "data": payload})

    @app.get("/api/115/list")
    @login_required
    def api_115_list() -> Any:
        relative = request.args.get("path", "")
        try:
            return jsonify({"ok": True, "data": cloud115.list_dir(relative)})
        except ValueError as exc:
            return _json_error(str(exc))

    @app.get("/api/115/status")
    @login_required
    def api_115_status() -> Any:
        return jsonify({"ok": True, "data": cloud115.status()})

    @app.post("/api/115/queue")
    @login_required
    def api_115_queue() -> Any:
        payload = request.get_json(silent=True) or {}
        paths = payload.get("paths")
        if not isinstance(paths, list) or not paths:
            return _json_error("请选择至少一个 115 文件")
        try:
            jobs = cloud115.enqueue(
                [str(path) for path in paths],
                worker.config.watch_dir,
            )
        except (OSError, ValueError) as exc:
            return _json_error(str(exc))
        return jsonify({"ok": True, "data": jobs})

    @app.get("/api/jobs")
    @login_required
    def api_jobs() -> Any:
        limit = max(1, min(200, int(request.args.get("limit", "50"))))
        return jsonify({"ok": True, "data": jobs.list(limit)})

    @app.get("/api/logs")
    @login_required
    def api_logs() -> Any:
        limit = max(1, min(600, int(request.args.get("limit", "200"))))
        return jsonify({"ok": True, "data": logs.entries(limit)})

    @app.get("/api/files")
    @login_required
    def api_files() -> Any:
        current_config = worker.config
        results: list[dict[str, Any]] = []
        ignored_roots = [
            root
            for root in (
                current_config.output_dir,
                current_config.state_dir,
                current_config.trash_dir,
            )
            if root.resolve() != current_config.watch_dir.resolve()
            and is_relative_to(root, current_config.watch_dir)
        ]
        for path in current_config.watch_dir.rglob("*"):
            try:
                if not path.is_file():
                    continue
                if path.name.startswith(".") or path.suffix.lower() not in current_config.video_extensions:
                    continue
                if path.name.lower().endswith(current_config.temp_suffixes):
                    continue
                if any(is_relative_to(path, root) for root in ignored_roots):
                    continue
                stat = path.stat()
            except OSError:
                continue
            record = worker.file_record(path)
            results.append(
                {
                    "name": path.name,
                    "path": str(path),
                    "size": stat.st_size,
                    "modified": stat.st_mtime,
                    "status": (record or {}).get("status", "pending"),
                    "error": (record or {}).get("error", ""),
                }
            )
        results.sort(key=lambda item: item["modified"], reverse=True)
        return jsonify({"ok": True, "data": results[:200]})

    @app.get("/api/fs")
    @login_required
    def api_fs() -> Any:
        mode = request.args.get("mode", "dir")
        if mode not in {"dir", "video"}:
            return _json_error("mode 必须是 dir 或 video")
        raw_path = request.args.get("path", "").strip()
        roots = _browse_roots()
        root_payload = [{"name": str(root), "path": str(root)} for root in roots]
        if not raw_path:
            return jsonify(
                {
                    "ok": True,
                    "data": {
                        "path": "",
                        "parent": None,
                        "roots": root_payload,
                        "entries": [
                            {"name": str(root), "path": str(root), "type": "dir"}
                            for root in roots
                        ],
                        "selectable": False,
                    },
                }
            )
        path = Path(raw_path).expanduser()
        if not path.is_absolute():
            return _json_error("目录必须是绝对路径")
        try:
            path = path.resolve()
        except OSError as exc:
            return _json_error(f"无法解析目录：{exc}")
        if not any(is_relative_to(path, root) for root in roots):
            return _json_error("目录不在可浏览范围内", 403)
        if not path.is_dir():
            return _json_error("路径不是目录")
        try:
            current_config = store.effective_config()
        except Exception:
            current_config = worker.config
        if mode == "video" and not is_relative_to(path, current_config.watch_dir):
            return _json_error("选择文件仅限当前监听目录，请先修改监听目录", 403)

        parent: str | None = None
        if path.parent != path and any(is_relative_to(path.parent, root) for root in roots):
            parent = str(path.parent)

        entries: list[dict[str, Any]] = []
        try:
            children = sorted(path.iterdir(), key=lambda item: (not item.is_dir(), item.name.lower()))
        except OSError as exc:
            return _json_error(f"无法读取目录：{exc}")
        for child in children:
            if child.name.startswith("."):
                continue
            try:
                if child.is_dir():
                    entries.append({"name": child.name, "path": str(child), "type": "dir"})
                elif mode == "video" and child.suffix.lower() in current_config.video_extensions:
                    stat = child.stat()
                    entries.append(
                        {
                            "name": child.name,
                            "path": str(child),
                            "type": "file",
                            "size": stat.st_size,
                            "modified": stat.st_mtime,
                        }
                    )
            except OSError:
                continue
            if len(entries) >= 500:
                break
        return jsonify(
            {
                "ok": True,
                "data": {
                    "path": str(path),
                    "parent": parent,
                    "roots": root_payload,
                    "entries": entries,
                    "selectable": mode == "dir",
                },
            }
        )

    @app.post("/api/scan")
    @login_required
    def api_scan() -> Any:
        worker.request_scan()
        return jsonify({"ok": True})

    @app.post("/api/pause")
    @login_required
    def api_pause() -> Any:
        worker.pause()
        return jsonify({"ok": True, "paused": True})

    @app.post("/api/resume")
    @login_required
    def api_resume() -> Any:
        worker.resume()
        return jsonify({"ok": True, "paused": False})

    @app.post("/api/process")
    @login_required
    def api_process() -> Any:
        payload = request.get_json(silent=True) or {}
        raw_path = str(payload.get("path") or "").strip()
        if not raw_path:
            return _json_error("缺少文件路径")
        try:
            job = worker.enqueue(Path(raw_path))
        except (OSError, ValueError) as exc:
            return _json_error(str(exc))
        return jsonify({"ok": True, "job": job})

    @app.get("/api/settings")
    @login_required
    def api_settings_get() -> Any:
        return jsonify({"ok": True, "data": store.public()})

    @app.post("/api/settings")
    @login_required
    def api_settings_save() -> Any:
        nonlocal settings_error
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return _json_error("请求体必须是 JSON 对象")
        try:
            new_config = store.save(payload)
            worker.reload(new_config)
            cloud115.update_config(new_config)
            settings_error = ""
        except (OSError, ValueError) as exc:
            return _json_error(str(exc))
        return jsonify({"ok": True, "data": store.public()})

    @app.post("/api/test/llm")
    @login_required
    def api_test_llm() -> Any:
        try:
            current = store.effective_config()
            results = []
            for model in current.llm_models:
                try:
                    reply = _probe_llm(
                        base_url=current.llm_base_url,
                        api_key=current.llm_api_key,
                        timeout=min(current.api_timeout, 90),
                        model=model,
                    )
                    results.append(
                        {"model": model, "ok": True, "message": reply[:120]}
                    )
                except Exception as exc:
                    results.append(
                        {"model": model, "ok": False, "message": str(exc)[:240]}
                    )
            working = [item for item in results if item["ok"]]
            if not working:
                detail = "；".join(
                    f"{item['model']}: {item['message']}" for item in results
                )
                return _json_error(f"主 LLM 全部失败：{detail}", 502)
            return jsonify(
                {
                    "ok": True,
                    "message": "；".join(
                        f"{item['model']}: {item['message']}" for item in results
                    ),
                    "model": working[0]["model"],
                    "models": results,
                }
            )
        except Exception as exc:
            return _json_error(f"主 LLM 测试失败：{exc}", 502)

    @app.post("/api/test/llm/fallback")
    @login_required
    def api_test_llm_fallback() -> Any:
        try:
            current = store.effective_config()
            if not current.llm_fallback_model.strip():
                return _json_error("未配置备用模型，请先填写备用模型并保存设置。")
            reply = _probe_llm(
                base_url=current.llm_fallback_base_url,
                api_key=current.llm_fallback_api_key,
                timeout=min(current.api_timeout, 90),
                model=current.llm_fallback_model,
            )
            return jsonify(
                {
                    "ok": True,
                    "message": reply[:200],
                    "model": current.llm_fallback_model,
                    "enabled": current.llm_fallback_enabled,
                }
            )
        except Exception as exc:
            return _json_error(f"备用 LLM 测试失败：{exc}", 502)

    @app.post("/api/test/asr")
    @login_required
    def api_test_asr() -> Any:
        temp_path: Path | None = None
        try:
            current = store.effective_config()
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as handle:
                temp_path = Path(handle.name)
            with wave.open(str(temp_path), "wb") as wav_file:
                wav_file.setnchannels(1)
                wav_file.setsampwidth(2)
                wav_file.setframerate(16000)
                wav_file.writeframes(b"\x00\x00" * 16000)
            client = create_asr_client(current)
            try:
                probe = client.probe_transcription(
                    temp_path,
                    model=current.asr_model,
                )
            finally:
                client.close()
            if probe["supports_timestamps"]:
                return jsonify(
                    {
                        "ok": True,
                        "supported": True,
                        "message": (
                            f"ASR 接口可用，支持时间戳（{probe.get('format', 'unknown')}）。"
                            f" 静音测试返回 {probe.get('segments', 0)} 个片段。"
                        ),
                    }
                )
            return jsonify(
                {
                    "ok": True,
                    "supported": False,
                    "message": (
                        "ASR 接口可访问，但只返回 text/json，没有 segments 时间戳，"
                        "无法生成 SRT。请改用支持 verbose_json 的 Whisper 接口，"
                        f"当前模型：{current.asr_model}。"
                    ),
                }
            )
        except ApiError as exc:
            return _json_error(f"ASR 测试失败：{exc}", 502)
        except Exception as exc:
            return _json_error(f"ASR 测试失败：{exc}", 502)
        finally:
            if temp_path:
                try:
                    temp_path.unlink()
                except OSError:
                    pass

    @app.get("/healthz")
    def healthz() -> Any:
        try:
            alive = bool(worker.status().get("running"))
        except Exception:
            alive = False
        return jsonify({"ok": alive}), 200 if alive else 503

    @app.errorhandler(404)
    def not_found(_: Any) -> Any:
        if is_api_request():
            return _json_error("接口不存在", 404)
        return render_template("error.html", code=404, message="页面不存在"), 404

    @app.errorhandler(403)
    def forbidden(_: Any) -> Any:
        if is_api_request():
            return _json_error("没有权限或 CSRF 校验失败", 403)
        return render_template("error.html", code=403, message="没有权限"), 403

    @app.errorhandler(500)
    def server_error(_: Any) -> Any:
        if is_api_request():
            return _json_error("服务器内部错误", 500)
        return render_template("error.html", code=500, message="服务器内部错误"), 500

    return app


def run_web(config: Config) -> None:
    if not config.web_password:
        raise RuntimeError("WEB_PASSWORD 未设置。开启 Web 管理端前必须设置登录密码。")
    if not config.web_secret_key:
        log.warning("WEB_SECRET_KEY 未设置，本次启动使用临时密钥；重启后登录会话会失效。")

    app = create_app(config)
    log.info("Web UI listening on http://%s:%s", config.web_host, config.web_port)
    if not config.web_cookie_secure:
        log.warning(
            "WEB_COOKIE_SECURE=false。仅在本机或局域网 HTTP 调试时使用；"
            "外网访问请用 HTTPS 反向代理并设为 true。"
        )
    try:
        from waitress import serve

        serve(app, host=config.web_host, port=config.web_port, threads=8)
    except ImportError:
        log.warning("waitress 未安装，退回 Flask 开发服务器")
        app.run(host=config.web_host, port=config.web_port, threaded=True)
