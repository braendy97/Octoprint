
import re
import html
import json
import pathlib

import yaml
import flask
import requests

ROOT = (
    pathlib.Path.home()
    / ".config/octoprint-materialverwaltung"
)

PREFIX = "/plugin/materialverwaltung/"
HOST = __import__("os").environ['MV_GATEWAY_HOST']
ORIGIN = "https://" + HOST

CSRF_COOKIE = "csrf_token_P8443"

MAX_BODY = 2 * 1024 * 1024

ROLL_PATTERN = re.compile(
    r"rolle/(F[0-9]{4})(?:/(foto|ergaenzen|aktion))?"
)


def forward_to_octoprint(method, path, query, body):

    config = (
        pathlib.Path.home()
        / ".octoprint/config.yaml"
    )

    cfg = yaml.safe_load(
        config.read_text(encoding="utf-8")
    ) or {}

    key = (cfg.get("api") or {}).get("key")

    if not isinstance(key, str) or not key:
        raise RuntimeError("LOCAL_API_UNAVAILABLE")

    headers = {
        "X-Api-Key": key,
        "Accept": "application/json, text/html"
    }

    if method == "POST":
        headers["Content-Type"] = "application/json"

    with requests.Session() as session:

        session.trust_env = False

        response = session.request(
            method,
            "http://127.0.0.1:5000" + path,
            params=query,
            data=body,
            headers=headers,
            timeout=(5, 300),
            allow_redirects=False
        )

        if 300 <= response.status_code < 400:
            raise RuntimeError("UPSTREAM_REDIRECT_BLOCKED")

        content = response.content

        if len(content) > 4 * 1024 * 1024:
            raise RuntimeError("UPSTREAM_RESPONSE_TOO_LARGE")

        content_type = response.headers.get(
            "Content-Type", "text/plain"
        )

        mime = content_type.split(";")[0].strip().lower()

        if mime not in (
            "text/html",
            "text/plain",
            "application/json"
        ):
            raise RuntimeError("UPSTREAM_MIME_BLOCKED")

        return content, response.status_code, content_type


def pairing_page(code, failed=False):

    message = (
        "<p style='color:darkred'>"
        "Freigabecode ungueltig oder abgelaufen.</p>"
        if failed else ""
    )

    action = html.escape(
        PREFIX + "rolle/" + code + "/aktion",
        quote=True
    )

    page = """
    <!DOCTYPE html>
    <html lang="de">
    <head>
      <meta charset="utf-8">
      <meta name="viewport"
            content="width=device-width, initial-scale=1">
      <title>Materialverwaltung - Geraet freigeben</title>
      <style>
        * {box-sizing:border-box}
        body {font-family:Arial,sans-serif;
              background:#f1f3f5;padding:16px}
        main {max-width:480px;margin:auto;background:white;
              padding:24px;border-radius:14px}
        input,button {font-size:17px;padding:12px;width:100%}
        button {margin-top:16px}
        h1 {font-size:23px}
      </style>
    </head>
    <body>
      <main>
        <h1>Handy einmalig freigeben</h1>
        <p>Danach ist keine OctoPrint-Anmeldung erforderlich.</p>
    """

    page += message

    page += (
        '<form method="post" action="' + action + '">'
        '<input type="hidden" name="action" value="pair">'
        '<p>Geraetename</p>'
        '<input name="label" maxlength="80" '
        'value="Samsung" required>'
        '<p>Einmaliger Freigabecode</p>'
        '<input name="code" type="password" '
        'autocomplete="off" maxlength="32" '
        'minlength="32" required>'
        '<button type="submit">Geraet freigeben</button>'
        '</form></main></body></html>'
    )

    page = page.replace('</form>', '</form>' + '\n<script>\n(function () {\n    "use strict";\n\n    const form = document.querySelector("form");\n    const button = form.querySelector("button");\n    const message = document.createElement("p");\n\n    message.setAttribute("role", "alert");\n    form.appendChild(message);\n\n    form.addEventListener("submit", async function (event) {\n        event.preventDefault();\n\n        if (button.disabled) return;\n\n        button.disabled = true;\n        message.textContent = "Geraet wird freigegeben ...";\n\n        const data = new URLSearchParams(new FormData(form));\n        const destination = new URL(form.getAttribute("action"), location.href);\n\n        if (destination.origin !== location.origin ||\n            !destination.pathname.endsWith("/aktion")) {\n            message.textContent = "Ungueltige Zieladresse.";\n            button.disabled = false;\n            return;\n        }\n\n        const expected = new URL(destination.href);\n        expected.pathname = expected.pathname.slice(0, -7);\n\n        try {\n            const response = await fetch(destination.href, {\n                method: "POST",\n                mode: "cors",\n                credentials: "same-origin",\n                referrerPolicy: "no-referrer",\n                redirect: "follow",\n                cache: "no-store",\n                body: data\n            });\n\n            if (response.ok &&\n                response.redirected &&\n                response.url === expected.href) {\n\n                form.elements.code.value = "";\n                location.replace(expected.href);\n                return;\n            }\n\n            message.textContent =\n                "Freigabe fehlgeschlagen (HTTP " +\n                response.status +\n                "). Bitte Code kontrollieren.";\n\n        } catch (error) {\n            message.textContent =\n                "Verbindung fehlgeschlagen. Bitte erneut versuchen.";\n        } finally {\n            button.disabled = false;\n        }\n    });\n})();\n</script>\n', 1)
    return page


def create_app(auth, state=None, forward=None):

    app = flask.Flask(
        "materialverwaltung_gateway",
        static_folder=None
    )

    app.config["MAX_CONTENT_LENGTH"] = MAX_BODY

    state = state if state is not None else auth.STATE

    forward = (
        forward
        if forward is not None
        else forward_to_octoprint
    )

    def refresh_cookies(response, token):

        response.set_cookie(
            auth.COOKIE_NAME,
            token,
            max_age=auth.COOKIE_MAX_AGE,
            secure=True,
            httponly=True,
            samesite="Lax",
            path=PREFIX
        )

        response.set_cookie(
            CSRF_COOKIE,
            auth.csrf_token(token),
            max_age=auth.COOKIE_MAX_AGE,
            secure=True,
            httponly=False,
            samesite="Lax",
            path=PREFIX
        )

        return response

    @app.after_request
    def secure_response(response):

        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"

        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; "
            "connect-src 'self'; "
            "object-src 'none'; "
            "base-uri 'none'; "
            "frame-ancestors 'none'; "
            "form-action 'self'"
        )

        return response

    @app.route(
        PREFIX,
        defaults={"tail": ""},
        methods=["GET"]
    )
    @app.route(
        PREFIX + "<path:tail>",
        methods=["GET", "POST"]
    )
    def route(tail):

        request = flask.request

        if request.host != HOST:
            flask.abort(403)

        if request.method not in ("GET", "POST"):
            flask.abort(405)

        match = ROLL_PATTERN.fullmatch(tail)

        code = match.group(1) if match else None
        operation = match.group(2) if match else None

        if code == "F0000":
            flask.abort(404)

        if request.method == "GET":

            if tail not in ("", "status", "etiketten"):

                if not match or operation is not None:
                    flask.abort(404)

        else:

            if not match or operation not in (
                "foto", "ergaenzen", "aktion"
            ):
                flask.abort(404)

        query = {}

        if request.args:

            if tail != "etiketten":
                flask.abort(400)

            if set(request.args.keys()) != {"start"}:
                flask.abort(400)

            values = request.args.getlist("start")

            if len(values) != 1:
                flask.abort(400)

            if not re.fullmatch(r"[0-9]{1,4}", values[0]):
                flask.abort(400)

            start = int(values[0])

            if not 1 <= start <= 9970:
                flask.abort(400)

            query = {"start": str(start)}

        token = request.cookies.get(auth.COOKIE_NAME)

        try:
            device = auth.authenticate(token, state)
        except Exception:
            flask.abort(503)

        # Pairing has its own one-time authorization.
        if (
            request.method == "POST"
            and operation == "aktion"
            and request.mimetype == "application/x-www-form-urlencoded"
        ):

            if device is not None:
                flask.abort(409)

            if request.headers.get("Origin") != ORIGIN:
                flask.abort(403)

            if (
                request.content_length is None
                or request.content_length > 4096
            ):
                flask.abort(413)

            if request.form.get("action") != "pair":
                flask.abort(400)

            try:

                paired = auth.redeem_pairing(
                    request.form.get("code", ""),
                    request.form.get("label", ""),
                    state
                )

            except ValueError:
                flask.abort(400)

            except Exception:
                flask.abort(503)

            if paired is None:
                return pairing_page(code, True), 403

            response = flask.redirect(
                PREFIX + "rolle/" + code,
                code=303
            )

            return refresh_cookies(
                response, paired["token"]
            )

        if device is None:

            if request.method == "GET" and code:

                return pairing_page(code)

            flask.abort(403)

        body = None

        if request.method == "POST":

            try:

                authorized = auth.authorize_post(
                    token,
                    request.headers.get("X-CSRF-Token"),
                    request.headers.get("Origin"),
                    state
                )

            except Exception:
                flask.abort(503)

            if authorized is None:
                flask.abort(403)

            if request.mimetype != "application/json":
                flask.abort(415)

            limit = MAX_BODY if operation == "foto" else 65536

            if (
                request.content_length is None
                or request.content_length > limit
            ):
                flask.abort(413)

            data = request.get_json(silent=True)

            if not isinstance(data, dict):
                flask.abort(400)

            if operation == "aktion":

                if data.get("action") not in (
                    "register", "activate", "archive",
                    "tower_prepare_quick", "tower_prepare_full",
                    "tower_print", "tower_result_save"
                ):
                    flask.abort(400)

                if data.get("action") == "tower_print":
                    if (
                        set(data) != {"action", "token", "confirmed"}
                        or data.get("confirmed") is not True
                        or not isinstance(data.get("token"), str)
                        or not re.fullmatch(
                            r"[a-f0-9]{64}", data["token"]
                        )
                    ):
                        return flask.jsonify({
                            "ok": False,
                            "message": "Druckfreigabe ungueltig."
                        }), 400

            body = json.dumps(
                data, ensure_ascii=False
            ).encode("utf-8")

        try:

            content, status, content_type = forward(
                request.method,
                PREFIX + tail,
                query,
                body
            )

        except Exception:

            return flask.jsonify({
                "ok": False,
                "message": (
                    "Materialverwaltung momentan nicht erreichbar."
                )
            }), 503

        response = flask.Response(
            content,
            status=status,
            content_type=content_type
        )

        # Only the gateway's own cookies are returned.
        return refresh_cookies(response, token)

    return app
