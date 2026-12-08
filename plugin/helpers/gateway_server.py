
import sys
import stat
import os
import pathlib
import asyncio
import importlib.util

from concurrent.futures import ThreadPoolExecutor

from tornado.httpserver import HTTPServer
from tornado.netutil import bind_sockets
from tornado.wsgi import WSGIContainer

ROOT = (
    pathlib.Path.home()
    / ".config/octoprint-materialverwaltung"
)


def load_private_module(name):

    path = ROOT / (name + ".py")

    if path.is_symlink() or not path.is_file():
        raise RuntimeError("MODULE_INVALID")

    if path.stat().st_uid != os.getuid():
        raise RuntimeError("MODULE_OWNER_INVALID")

    if stat.S_IMODE(path.stat().st_mode) != 0o600:
        raise RuntimeError("MODULE_PERMISSIONS_INVALID")

    spec = importlib.util.spec_from_file_location(
        "mv_" + name, path
    )

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


async def serve(port=8768, state=None):

    auth = load_private_module("device_auth")
    gateway = load_private_module("gateway")

    application = gateway.create_app(
        auth, state=state
    )

    with ThreadPoolExecutor(
        max_workers=4,
        thread_name_prefix="mv-gateway"
    ) as executor:

        container = WSGIContainer(
            application,
            executor=executor
        )

        server = HTTPServer(
            container,
            xheaders=False,
            max_body_size=2 * 1024 * 1024,
            max_header_size=32768,
            body_timeout=30
        )

        sockets = bind_sockets(
            port,
            address="127.0.0.1"
        )

        server.add_sockets(sockets)

        print(
            "LISTEN_PORT="
            + str(sockets[0].getsockname()[1]),
            flush=True
        )

        try:

            await asyncio.Event().wait()

        finally:

            server.stop()
            await server.close_all_connections()


def run(port=8768, state=None):

    asyncio.run(
        serve(port=port, state=state)
    )


if __name__ == "__main__":

    run()
