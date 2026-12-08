
import os
import re
import json
import stat
import time
import hmac
import fcntl
import hashlib
import secrets
import pathlib
import tempfile

from contextlib import contextmanager

ROOT = (
    pathlib.Path.home()
    / ".config/octoprint-materialverwaltung"
)

STATE = ROOT / "devices.json"

COOKIE_NAME = "__Secure-mv_device"
COOKIE_PATH = "/plugin/materialverwaltung/"
COOKIE_MAX_AGE = 365 * 24 * 60 * 60

ORIGIN = __import__("os").environ['MV_NETWORK_DEVICE_AUTH_27_9']

PAIR_LIFETIME = 600
MAX_DEVICES = 16


def digest(value):

    return hashlib.sha256(
        value.encode("ascii")
    ).hexdigest()


def valid_token(value):

    return (
        isinstance(value, str)
        and re.fullmatch(r"[a-f0-9]{64}", value)
        is not None
    )


def private_file(path):

    if path.is_symlink() or not path.is_file():
        raise RuntimeError("PRIVATE_FILE_INVALID")

    info = path.stat()

    if info.st_uid != os.getuid():
        raise RuntimeError("PRIVATE_OWNER_INVALID")

    if stat.S_IMODE(info.st_mode) != 0o600:
        raise RuntimeError("PRIVATE_MODE_INVALID")


def read_state(path):

    if path.is_symlink():
        raise RuntimeError("STATE_SYMLINK")

    if not path.exists():

        return {
            "version": 1,
            "devices": {},
            "pairing": None
        }

    private_file(path)

    state = json.loads(
        path.read_text(encoding="utf-8")
    )

    if not isinstance(state, dict):
        raise RuntimeError("STATE_INVALID")

    if state.get("version") != 1:
        raise RuntimeError("STATE_VERSION_INVALID")

    devices = state.get("devices")

    if not isinstance(devices, dict):
        raise RuntimeError("DEVICES_INVALID")

    if len(devices) > MAX_DEVICES:
        raise RuntimeError("DEVICE_LIMIT_INVALID")

    hashes = set()

    for identifier, item in devices.items():

        if not re.fullmatch(r"[a-f0-9]{32}", identifier):
            raise RuntimeError("DEVICE_ID_INVALID")

        if not isinstance(item, dict):
            raise RuntimeError("DEVICE_INVALID")

        hashed = item.get("token_hash")

        if not valid_token(hashed):
            raise RuntimeError("TOKEN_HASH_INVALID")

        if hashed in hashes:
            raise RuntimeError("DUPLICATE_TOKEN")

        hashes.add(hashed)

        if not isinstance(item.get("label"), str):
            raise RuntimeError("DEVICE_LABEL_INVALID")

        if type(item.get("created")) is not int:
            raise RuntimeError("DEVICE_DATE_INVALID")

    pairing = state.get("pairing")

    if pairing is not None:

        if not isinstance(pairing, dict):
            raise RuntimeError("PAIRING_INVALID")

        if not valid_token(pairing.get("code_hash")):
            raise RuntimeError("PAIR_HASH_INVALID")

        if type(pairing.get("expires")) is not int:
            raise RuntimeError("PAIR_EXPIRY_INVALID")

    return state


def write_state(path, state):

    fd, temporary = tempfile.mkstemp(
        prefix=".devices-",
        dir=path.parent
    )

    try:

        with os.fdopen(fd, "w", encoding="utf-8") as file:

            json.dump(state, file, indent=2)
            file.flush()
            os.fsync(file.fileno())

        os.chmod(temporary, 0o600)
        os.replace(temporary, path)

        directory_fd = os.open(
            path.parent, os.O_DIRECTORY
        )

        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)

    finally:

        if os.path.exists(temporary):
            os.unlink(temporary)


@contextmanager
def locked(path):

    lock_path = path.with_suffix(".lock")

    fd = os.open(
        lock_path,
        os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
        0o600
    )

    with os.fdopen(fd, "r+") as lock:

        info = os.fstat(lock.fileno())

        if info.st_uid != os.getuid():
            raise RuntimeError("LOCK_OWNER_INVALID")

        if stat.S_IMODE(info.st_mode) != 0o600:
            raise RuntimeError("LOCK_MODE_INVALID")

        fcntl.flock(
            lock.fileno(),
            fcntl.LOCK_EX
        )

        try:
            yield
        finally:
            fcntl.flock(
                lock.fileno(),
                fcntl.LOCK_UN
            )


def issue_pairing(path=STATE):

    # Only a trusted local administration interface
    # may call this function.

    with locked(path):

        state = read_state(path)

        if len(state["devices"]) >= MAX_DEVICES:
            raise RuntimeError("DEVICE_LIMIT_REACHED")

        code = secrets.token_hex(16)

        state["pairing"] = {
            "code_hash": digest(code),
            "expires": int(time.time()) + PAIR_LIFETIME
        }

        write_state(path, state)

        return code


def redeem_pairing(code, label, path=STATE):

    if not isinstance(code, str):
        return None

    if not re.fullmatch(r"[a-f0-9]{32}", code):
        return None

    if not isinstance(label, str):
        raise ValueError("DEVICE_LABEL_INVALID")

    label = label.strip()

    if not 1 <= len(label) <= 80:
        raise ValueError("DEVICE_LABEL_INVALID")

    if any(ord(c) < 32 or ord(c) == 127 for c in label):
        raise ValueError("DEVICE_LABEL_INVALID")

    with locked(path):

        state = read_state(path)
        pairing = state["pairing"]

        if pairing is None:
            return None

        if pairing["expires"] <= int(time.time()):
            return None

        if not hmac.compare_digest(
            pairing["code_hash"], digest(code)
        ):
            return None

        if len(state["devices"]) >= MAX_DEVICES:
            return None

        token = secrets.token_hex(32)
        identifier = secrets.token_hex(16)

        state["devices"][identifier] = {
            "label": label,
            "token_hash": digest(token),
            "created": int(time.time())
        }

        state["pairing"] = None

        write_state(path, state)

        return {
            "device_id": identifier,
            "token": token
        }


def authenticate(token, path=STATE):

    if not valid_token(token):
        return None

    hashed = digest(token)

    state = read_state(path)

    for identifier, device in state["devices"].items():

        if hmac.compare_digest(
            device["token_hash"], hashed
        ):

            return {
                "device_id": identifier,
                "label": device["label"],
                "created": device["created"]
            }

    return None


def csrf_token(token):

    if not valid_token(token):
        raise ValueError("DEVICE_TOKEN_INVALID")

    return hmac.new(
        bytes.fromhex(token),
        b"octopi-materialverwaltung-csrf-v1",
        hashlib.sha256
    ).hexdigest()


def authorize_post(token, csrf, origin, path=STATE):

    if origin != ORIGIN:
        return None

    if not valid_token(csrf):
        return None

    device = authenticate(token, path)

    if device is None:
        return None

    if not hmac.compare_digest(
        csrf_token(token), csrf
    ):
        return None

    return device


def list_devices(path=STATE):

    state = read_state(path)

    return [
        {
            "device_id": identifier,
            "label": item["label"],
            "created": item["created"]
        }
        for identifier, item in state["devices"].items()
    ]


def revoke(identifier, path=STATE):

    # Administrative operation only.

    with locked(path):

        state = read_state(path)

        if identifier not in state["devices"]:
            return False

        del state["devices"][identifier]

        write_state(path, state)

        return True
