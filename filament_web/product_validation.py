import math
import re
import unicodedata
from urllib.parse import urlparse

TEXT_FIELDS = {'manufacturer', 'product_name', 'sku', 'ean', 'material', 'material_variant', 'color', 'color_code', 'manufacturer_url', 'datasheet_url'}

NUMBER_FIELDS = {'density_g_cm3': (0.1, 10), 'diameter_mm': (0.5, 5), 'net_weight_g': (1, 20000), 'nozzle_min_c': (0, 500), 'nozzle_max_c': (0, 500), 'bed_min_c': (0, 200), 'bed_max_c': (0, 200), 'drying_temp_c': (0, 200), 'drying_hours': (0, 1000), 'empty_spool_weight_g': (1, 5000), 'max_print_speed_mm_s': (1, 2000), 'cooling_fan_percent': (0, 100)}

def normalized(value):
    return ' '.join(unicodedata.normalize('NFKC', str(value)).casefold().split())

def canonical_ean(value):
    value = str(value).strip()
    if not re.fullmatch('[0-9]+', value):
        raise ValueError('EAN_INVALID')
    if len(value) not in (8, 12, 13, 14):
        raise ValueError('EAN_LENGTH_INVALID')
    total = sum((int(digit) * (3 if i % 2 == 0 else 1) for i, digit in enumerate(reversed(value[:-1]))))
    check = (10 - total % 10) % 10
    if int(value[-1]) != check:
        raise ValueError('EAN_CHECK_DIGIT_INVALID')
    return value.zfill(14)


def normalize_manufacturer_url(value):
    """Allow a normal domain without requiring a URL scheme."""
    if not isinstance(value, str):
        raise ValueError('PRODUCT_URL_INVALID')

    value = value.strip()

    if not value:
        return value

    if (
        any(
            c.isspace() or ord(c) < 32 or ord(c) == 127
            for c in value
        )
        or '\\' in value
    ):
        raise ValueError('PRODUCT_URL_INVALID')

    explicit = bool(
        re.match(r'^https?://', value, re.IGNORECASE)
    )

    if not explicit:
        if '://' in value or value.startswith(('/', '#', '?')):
            raise ValueError('PRODUCT_URL_INVALID')

        value = 'https://' + value

    if len(value) > 1024:
        raise ValueError('PRODUCT_TEXT_TOO_LONG')

    parts = urlparse(value)

    if (
        parts.scheme.lower() not in ('http', 'https')
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
    ):
        raise ValueError('PRODUCT_URL_INVALID')

    # Validate an optional port.
    _ = parts.port

    if not explicit:
        # A shorthand must be a real domain-shaped
        # address, not arbitrary text or a URI scheme.
        hostname = parts.hostname.encode('idna').decode('ascii')
        hostname = hostname.removesuffix('.')

        if '.' not in hostname or len(hostname) > 253:
            raise ValueError('PRODUCT_URL_INVALID')

        for label in hostname.split('.'):
            if not re.fullmatch(
                r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?',
                label,
            ):
                raise ValueError('PRODUCT_URL_INVALID')

    return value


def clean_product(data):
    if not isinstance(data, dict):
        raise ValueError('PRODUCT_INVALID')
    result = {}
    for name in TEXT_FIELDS:
        value = data.get(name)
        if value in (None, ''):
            continue
        if not isinstance(value, str):
            raise ValueError('PRODUCT_TEXT_INVALID')
        value = value.strip()
        if not value:
            continue
        if len(value) > 1024:
            raise ValueError('PRODUCT_TEXT_TOO_LONG')
        if name == 'ean':
            canonical_ean(value)
        if name == 'manufacturer_url':
            value = normalize_manufacturer_url(value)
        if name.endswith('_url'):
            url = urlparse(value)
            if url.scheme not in ('http', 'https'):
                raise ValueError('PRODUCT_URL_INVALID')
            if not url.hostname or url.username or url.password:
                raise ValueError('PRODUCT_URL_INVALID')
        result[name] = value
    for name, limits in NUMBER_FIELDS.items():
        value = data.get(name)
        if value in (None, ''):
            continue
        if type(value) not in (int, float):
            raise ValueError('PRODUCT_NUMBER_INVALID')
        if not math.isfinite(value):
            raise ValueError('PRODUCT_NUMBER_INVALID')
        if not limits[0] <= value <= limits[1]:
            raise ValueError('PRODUCT_NUMBER_OUT_OF_RANGE')
        result[name] = float(value)
    for low, high in (('nozzle_min_c', 'nozzle_max_c'), ('bed_min_c', 'bed_max_c')):
        if low in result and high in result:
            if result[low] > result[high]:
                raise ValueError('PRODUCT_RANGE_INVALID')
    return result
