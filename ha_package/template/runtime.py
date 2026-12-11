"""Home Assistant ingress-only runtime for Filamentverwaltung."""

from __future__ import annotations

import json
import os
import re
import secrets
import stat
import tempfile

from pathlib import Path

from flask import request, session

from filament_web.app import create_app, default_research
from filament_web.photo import mv_photo_gemini


SUPERVISOR_IP = "172.30.32.2"
INGRESS_PORT = 8099
MAX_REQUEST_BYTES = 8_000_000


class IngressOnly:
    """Authenticate transport through the Supervisor network boundary.

    Forwarded client IPs are deliberately not trusted.
    An authenticated HA user identity is also required.
    """

    def __init__(self, application):
        self.application = application

    def __call__(self, environ, start_response):
        peer = environ.get("REMOTE_ADDR", "")
        user_id = environ.get(
            "HTTP_X_REMOTE_USER_ID", ""
        )

        allowed = (
            peer == SUPERVISOR_IP
            and isinstance(user_id, str)
            and re.fullmatch(
                r"[A-Za-z0-9_-]{1,128}",
                user_id,
            )
        )

        if not allowed:
            body = b"Forbidden"

            start_response(
                "403 Forbidden",
                [
                    (
                        "Content-Type",
                        "text/plain; charset=utf-8",
                    ),
                    (
                        "Content-Length",
                        str(len(body)),
                    ),
                    (
                        "Cache-Control",
                        "no-store",
                    ),
                ],
            )

            return [body]

        environ["filament.confirmed_by"] = (
            "ha:" + user_id
        )

        return self.application(
            environ, start_response
        )


def private_directory(path):
    path = Path(path)

    if path.is_symlink():
        raise RuntimeError(
            "Private data directory invalid"
        )

    path.mkdir(
        parents=True,
        exist_ok=True,
        mode=0o700,
    )

    if os.name == "posix":
        os.chmod(path, 0o700)

    return path


def verify_private_file(path):
    if path.is_symlink() or not path.is_file():
        raise RuntimeError(
            "Private runtime file invalid"
        )

    if os.name == "posix":
        info = path.stat()

        if info.st_uid != os.getuid():
            raise RuntimeError(
                "Private runtime file owner invalid"
            )

        if stat.S_IMODE(info.st_mode) != 0o600:
            raise RuntimeError(
                "Private runtime file permissions invalid"
            )


def atomic_private_bytes(path, content):
    path = Path(path)

    if path.is_symlink():
        raise RuntimeError(
            "Private runtime file is a symlink"
        )

    fd, temporary = tempfile.mkstemp(
        prefix=".filament-",
        dir=path.parent,
    )

    temporary = Path(temporary)

    try:
        if os.name == "posix":
            os.fchmod(fd, 0o600)

        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())

        os.replace(temporary, path)

        if os.name == "posix":
            os.chmod(path, 0o600)

            directory_fd = os.open(
                path.parent,
                os.O_RDONLY | os.O_DIRECTORY,
            )

            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)

        verify_private_file(path)

    finally:
        if temporary.exists():
            temporary.unlink()


def write_private_json(path, value):
    atomic_private_bytes(
        path,
        json.dumps(
            value,
            ensure_ascii=False,
            indent=2,
        ).encode("utf-8"),
    )


def remove_generated_config(path):
    if path.is_symlink():
        raise RuntimeError(
            "Unexpected configuration symlink"
        )

    if path.exists():
        verify_private_file(path)
        path.unlink()


def load_session_key(data_dir):
    path = data_dir / "session-key.bin"

    if not path.exists():
        atomic_private_bytes(
            path,
            secrets.token_bytes(32),
        )

    verify_private_file(path)

    value = path.read_bytes()

    if len(value) != 32:
        raise RuntimeError(
            "Invalid persistent session key"
        )

    return value


def bounded_integer(value, minimum, maximum):
    return (
        type(value) is int
        and minimum <= value <= maximum
    )


def valid_key(value):
    return (
        isinstance(value, str)
        and bool(value.strip())
        and len(value) <= 1024
        and value == value.strip()
        and not any(
            character.isspace()
            for character in value
        )
    )


def configure_ai(data_dir, options):
    """Generate protected configuration from HA options.

    No API calls are performed here.
    Invalid optional AI settings never block manual roll entry.
    """

    if not isinstance(options, dict):
        raise RuntimeError(
            "Invalid Home Assistant options"
        )

    gemini_key = options.get("gemini_api_key")
    gemini_model = options.get("gemini_model")
    tavily_key = options.get("tavily_api_key")

    monthly = options.get(
        "research_monthly_limit", 30
    )

    per_product = options.get(
        "research_product_limit", 2
    )

    gemini_valid = (
        valid_key(gemini_key)
        and isinstance(gemini_model, str)
        and re.fullmatch(
            r"models/gemini-[A-Za-z0-9._-]+",
            gemini_model,
        ) is not None
    )

    photo_ready = bool(
        options.get("photo_enabled") is True
        and gemini_valid
    )

    research_ready = bool(
        options.get("research_enabled") is True
        and gemini_valid
        and valid_key(tavily_key)
        and tavily_key.startswith("tvly-")
        and bounded_integer(monthly, 1, 1000)
        and bounded_integer(per_product, 1, 20)
        and per_product <= monthly
    )

    gemini_path = data_dir / "gemini.json"
    tavily_path = data_dir / "tavily.json"

    if photo_ready or research_ready:
        write_private_json(
            gemini_path,
            {
                "api_key": gemini_key,
                "model": gemini_model,
                "google_search_enabled": False,
            },
        )
    else:
        remove_generated_config(gemini_path)

    if research_ready:
        write_private_json(
            tavily_path,
            {
                "api_key": tavily_key,
                "monthly_local_limit": monthly,
                "max_searches_per_product": per_product,
            },
        )
    else:
        remove_generated_config(tavily_path)

    return {
        "photo": photo_ready,
        "research": research_ready,
    }


def disabled_provider(*args, **kwargs):
    raise RuntimeError(
        "Optional AI function is disabled"
    )


def build_app(data_dir, options):
    data_dir = private_directory(data_dir)

    readiness = configure_ai(
        data_dir, options
    )

    if readiness["photo"]:
        def photo_provider(images):
            return mv_photo_gemini(
                images,
                config_path=data_dir / "gemini.json",
            )
    else:
        photo_provider = disabled_provider

    if readiness["research"]:
        def research_provider(product):
            return default_research(
                data_dir, product
            )
    else:
        research_provider = disabled_provider

    app = create_app(
        data_dir,
        photo_provider=photo_provider,
        research_provider=research_provider,
    )

    app.secret_key = load_session_key(
        data_dir
    )

    app.config.update(
        DEBUG=False,
        TESTING=False,
        MAX_CONTENT_LENGTH=MAX_REQUEST_BYTES,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_NAME="filament_ha_session",
    )

    @app.before_request
    def bind_session_to_ha_identity():
        identity = request.environ.get(
            "filament.confirmed_by"
        )

        if session.get("ha_identity") != identity:
            session.clear()
            session["ha_identity"] = identity

    app.wsgi_app = IngressOnly(
        app.wsgi_app
    )

    app.extensions["filament_ai_readiness"] = readiness

    return app


def main():
    os.umask(0o077)

    try:
        from waitress import serve

        options = json.loads(
            Path("/data/options.json").read_text(
                encoding="utf-8"
            )
        )

        app = build_app(
            Path("/data/filamentverwaltung"),
            options,
        )

        readiness = app.extensions[
            "filament_ai_readiness"
        ]

        print("FILAMENT_STARTUP=PASS", flush=True)

        print(
            "PHOTO_CONFIG_READY="
            + ("YES" if readiness["photo"] else "NO"),
            flush=True,
        )

        print(
            "RESEARCH_CONFIG_READY="
            + ("YES" if readiness["research"] else "NO"),
            flush=True,
        )

        print(
            "INGRESS_ONLY=YES",
            flush=True,
        )

        serve(
            app,
            host="0.0.0.0",
            port=INGRESS_PORT,
            threads=4,
            connection_limit=32,
            channel_timeout=180,
            max_request_body_size=MAX_REQUEST_BYTES,
            max_request_header_size=65536,
            expose_tracebacks=False,
            trusted_proxy=None,
            clear_untrusted_proxy_headers=True,
        )

    except Exception:
        # Never output option values, provider responses,
        # configuration contents or raw startup tracebacks.
        print(
            "FILAMENT_STARTUP=FAIL",
            flush=True,
        )

        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
