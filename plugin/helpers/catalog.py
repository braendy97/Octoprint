
import os
import re
import stat
import json
import math
import uuid
import copy
import fcntl
import tempfile
import pathlib
import datetime
import unicodedata

from urllib.parse import urlparse

ROOT = (
    pathlib.Path.home()
    / ".config/octoprint-materialverwaltung"
)

CATALOG = ROOT / "product-catalog.json"

TEXT_FIELDS = {
    "manufacturer",
    "product_name",
    "sku",
    "ean",
    "material",
    "material_variant",
    "color",
    "color_code",
    "manufacturer_url",
    "datasheet_url"
}

NUMBER_FIELDS = {
    "density_g_cm3": (0.1, 10),
    "diameter_mm": (0.5, 5),
    "net_weight_g": (1, 20000),
    "nozzle_min_c": (0, 500),
    "nozzle_max_c": (0, 500),
    "bed_min_c": (0, 200),
    "bed_max_c": (0, 200),
    "drying_temp_c": (0, 200),
    "drying_hours": (0, 1000),
    "empty_spool_weight_g": (1, 5000),
    "max_print_speed_mm_s": (1, 2000),
    "cooling_fan_percent": (0, 100)
}

IDENTITY_FIELDS = (
    "manufacturer",
    "product_name",
    "sku",
    "ean",
    "material",
    "material_variant",
    "color",
    "color_code",
    "diameter_mm",
    "net_weight_g"
)

FULL_IDENTITY = (
    "manufacturer",
    "product_name",
    "material",
    "color",
    "diameter_mm",
    "net_weight_g"
)


class CatalogConflict(ValueError):
    pass


def normalized(value):

    return " ".join(
        unicodedata.normalize(
            "NFKC", str(value)
        ).casefold().split()
    )


def canonical_ean(value):

    value = str(value).strip()

    if not re.fullmatch(r"[0-9]+", value):
        raise ValueError("EAN_INVALID")

    if len(value) not in (8, 12, 13, 14):
        raise ValueError("EAN_LENGTH_INVALID")

    total = sum(
        int(digit) * (3 if i % 2 == 0 else 1)
        for i, digit in enumerate(
            reversed(value[:-1])
        )
    )

    check = (10 - total % 10) % 10

    if int(value[-1]) != check:
        raise ValueError("EAN_CHECK_DIGIT_INVALID")

    return value.zfill(14)


def clean_product(data):

    if not isinstance(data, dict):
        raise ValueError("PRODUCT_INVALID")

    result = {}

    for name in TEXT_FIELDS:

        value = data.get(name)

        if value in (None, ""):
            continue

        if not isinstance(value, str):
            raise ValueError("PRODUCT_TEXT_INVALID")

        value = value.strip()

        if not value:
            continue

        if len(value) > 1024:
            raise ValueError("PRODUCT_TEXT_TOO_LONG")

        if name == "ean":
            canonical_ean(value)

        if name.endswith("_url"):

            url = urlparse(value)

            if url.scheme not in ("http", "https"):
                raise ValueError("PRODUCT_URL_INVALID")

            if not url.hostname or url.username or url.password:
                raise ValueError("PRODUCT_URL_INVALID")

        result[name] = value

    for name, limits in NUMBER_FIELDS.items():

        value = data.get(name)

        if value in (None, ""):
            continue

        if type(value) not in (int, float):
            raise ValueError("PRODUCT_NUMBER_INVALID")

        if not math.isfinite(value):
            raise ValueError("PRODUCT_NUMBER_INVALID")

        if not limits[0] <= value <= limits[1]:
            raise ValueError("PRODUCT_NUMBER_OUT_OF_RANGE")

        result[name] = float(value)

    for low, high in (
        ("nozzle_min_c", "nozzle_max_c"),
        ("bed_min_c", "bed_max_c")
    ):

        if low in result and high in result:
            if result[low] > result[high]:
                raise ValueError("PRODUCT_RANGE_INVALID")

    return result


def same(field, a, b):

    if field == "ean":
        return canonical_ean(a) == canonical_ean(b)

    if field in NUMBER_FIELDS:
        return float(a) == float(b)

    if field.endswith("_url"):
        return a == b

    return normalized(a) == normalized(b)


def compatible(a, b):

    return all(
        same(field, a[field], b[field])
        for field in IDENTITY_FIELDS
        if field in a and field in b
    )


def shared_equal(a, b, fields):

    return all(
        field in a
        and field in b
        and same(field, a[field], b[field])
        for field in fields
    )


def match_rank(a, b):

    if "ean" in a and "ean" in b:

        if same("ean", a["ean"], b["ean"]):
            return 3

        return 0

    if shared_equal(
        a, b, (
            "manufacturer",
            "sku",
            "color",
            "net_weight_g",
            "diameter_mm"
        )
    ):
        return 2

    if shared_equal(a, b, FULL_IDENTITY):

        if normalized(
            a.get("material_variant", "")
        ) == normalized(
            b.get("material_variant", "")
        ):
            return 1

    return 0


def sufficient_identity(product):

    if product.get("ean"):
        return True

    if all(
        product.get(field)
        for field in (
            "manufacturer",
            "sku",
            "color",
            "net_weight_g",
            "diameter_mm"
        )
    ):
        return True

    return all(
        product.get(field)
        for field in FULL_IDENTITY
    )


def check_private(path):

    if path.is_symlink() or not path.is_file():
        raise RuntimeError("CATALOG_FILE_INVALID")

    info = path.stat()

    if info.st_uid != os.getuid():
        raise RuntimeError("CATALOG_OWNER_INVALID")

    if stat.S_IMODE(info.st_mode) != 0o600:
        raise RuntimeError("CATALOG_PERMISSIONS_INVALID")


def read_state(path=CATALOG):

    if path.is_symlink():
        raise RuntimeError("CATALOG_SYMLINK")

    if not path.exists():
        return {"version": 1, "products": []}

    check_private(path)

    state = json.loads(
        path.read_text(encoding="utf-8")
    )

    if not isinstance(state, dict):
        raise RuntimeError("CATALOG_INVALID")

    if state.get("version") != 1:
        raise RuntimeError("CATALOG_VERSION_INVALID")

    records = state.get("products")

    if not isinstance(records, list):
        raise RuntimeError("CATALOG_RECORDS_INVALID")

    ids = set()
    eans = set()

    for item in records:

        if not isinstance(item, dict):
            raise RuntimeError("CATALOG_ENTRY_INVALID")

        identifier = item.get("id")

        if not isinstance(identifier, str):
            raise RuntimeError("CATALOG_ID_INVALID")

        if identifier in ids:
            raise RuntimeError("CATALOG_DUPLICATE_ID")

        ids.add(identifier)

        fields = item.get("fields")

        if fields != clean_product(fields):
            raise RuntimeError("CATALOG_FIELDS_INVALID")

        if not sufficient_identity(fields):
            raise RuntimeError("CATALOG_IDENTITY_INVALID")

        if fields.get("ean"):

            ean = canonical_ean(fields["ean"])

            if ean in eans:
                raise RuntimeError("CATALOG_DUPLICATE_EAN")

            eans.add(ean)

        if not isinstance(
            item.get("provenance"), dict
        ):
            raise RuntimeError("CATALOG_PROVENANCE_INVALID")

    return state


def write_state(path, state):

    fd, temporary = tempfile.mkstemp(
        prefix=".catalog-",
        dir=path.parent
    )

    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:

            json.dump(
                state,
                file,
                ensure_ascii=False,
                indent=2,
                allow_nan=False
            )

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


def find_match(product, state):

    candidates = []

    for item in state["products"]:

        stored = item["fields"]

        rank = match_rank(product, stored)

        if not rank:
            continue

        if not compatible(product, stored):

            if rank == 3:
                raise CatalogConflict(
                    "EAN_IDENTITY_CONFLICT"
                )

            continue

        candidates.append((rank, item))

    if not candidates:
        return None

    best_rank = max(
        rank for rank, item in candidates
    )

    best = [
        item for rank, item in candidates
        if rank == best_rank
    ]

    if len(best) != 1:
        raise CatalogConflict(
            "AMBIGUOUS_PRODUCT_MATCH"
        )

    return best[0]


def lookup(data, path=CATALOG):

    product = clean_product(data)

    record = find_match(
        product, read_state(path)
    )

    return copy.deepcopy(record)


def suggestions(data, path=CATALOG):

    product = clean_product(data)
    record = lookup(product, path)

    if record is None:
        return {}

    output = {}

    for field, value in record["fields"].items():

        if field not in product:

            output[field] = {
                "value": value,
                "catalog_id": record["id"],
                "provenance": copy.deepcopy(
                    record["provenance"].get(field)
                )
            }

    for low, high in (
        ("nozzle_min_c", "nozzle_max_c"),
        ("bed_min_c", "bed_max_c")
    ):

        low_value = product.get(
            low,
            output.get(low, {}).get("value")
        )

        high_value = product.get(
            high,
            output.get(high, {}).get("value")
        )

        if low_value is not None and high_value is not None:
            if low_value > high_value:

                output.pop(low, None)
                output.pop(high, None)

    return output


def clean_provenance(data, fields):

    output = {}

    if data is None:
        return output

    if not isinstance(data, dict):
        raise ValueError("PROVENANCE_INVALID")

    for field, item in data.items():

        if field not in fields:
            continue

        if not isinstance(item, dict):
            raise ValueError("PROVENANCE_ENTRY_INVALID")

        if "value" not in item:
            raise ValueError("PROVENANCE_VALUE_MISSING")

        if not same(
            field, item["value"], fields[field]
        ):
            raise ValueError("PROVENANCE_VALUE_MISMATCH")

        origin = item.get("origin")

        if origin not in (
            "label",
            "manufacturer",
            "third_party",
            "manual"
        ):
            raise ValueError("PROVENANCE_ORIGIN_INVALID")

        result = {
            "origin": origin,
            "value": fields[field]
        }

        if origin in ("manufacturer", "third_party"):

            url = item.get("source_url")
            evidence = item.get("evidence")

            if not isinstance(url, str):
                raise ValueError("PROVENANCE_URL_INVALID")

            parsed = urlparse(url)

            if (
                parsed.scheme != "https"
                or not parsed.hostname
                or parsed.username
                or parsed.password
            ):
                raise ValueError("PROVENANCE_URL_INVALID")

            if (
                not isinstance(evidence, str)
                or not evidence.strip()
                or len(evidence) > 1500
            ):
                raise ValueError("PROVENANCE_EVIDENCE_INVALID")

            result["source_url"] = url
            result["source_title"] = str(
                item.get("source_title", "")
            )[:300]

            result["evidence"] = evidence

        output[field] = result

    return output


def confirm(
    data,
    provenance=None,
    *,
    confirmed=False,
    path=CATALOG
):

    if confirmed is not True:
        raise ValueError("CONFIRMATION_REQUIRED")

    product = clean_product(data)

    evidence = clean_provenance(
        provenance, product
    )

    if not sufficient_identity(product):
        raise ValueError(
            "PRODUCT_IDENTITY_INSUFFICIENT"
        )

    lock = path.with_suffix(".lock")

    fd = os.open(
        lock,
        os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
        0o600
    )

    with os.fdopen(fd, "r+") as lock_file:

        info = os.fstat(lock_file.fileno())

        if info.st_uid != os.getuid():
            raise RuntimeError("CATALOG_LOCK_OWNER_INVALID")

        if stat.S_IMODE(info.st_mode) != 0o600:
            raise RuntimeError("CATALOG_LOCK_MODE_INVALID")

        fcntl.flock(
            lock_file.fileno(),
            fcntl.LOCK_EX
        )

        state = read_state(path)

        record = find_match(product, state)

        now = datetime.datetime.now(
            datetime.timezone.utc
        ).isoformat()

        if record is None:

            record = {
                "id": uuid.uuid4().hex,
                "created_at": now,
                "updated_at": now,
                "fields": {},
                "provenance": {}
            }

            state["products"].append(record)

        for field, value in product.items():

            if field in record["fields"]:

                if not same(
                    field,
                    value,
                    record["fields"][field]
                ):
                    raise CatalogConflict(
                        "CONFIRMED_VALUE_CONFLICT:" + field
                    )

                continue

            record["fields"][field] = value

            record["provenance"][field] = evidence.get(
                field,
                {
                    "origin": "manual",
                    "value": value
                }
            )

        clean_product(record["fields"])

        record["updated_at"] = now

        write_state(path, state)

        return copy.deepcopy(record)
