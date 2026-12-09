"""Build a self-contained, offline-only HTML preview."""

import argparse
import json
from pathlib import Path

from .core import load_profile

ROOT = Path(__file__).parent


def build_preview():
    template = (
        ROOT / "templates" / "leveling_tab.jinja2"
    ).read_text(encoding="utf-8")

    css = (
        ROOT / "static" / "css" / "leveling.css"
    ).read_text(encoding="utf-8")

    javascript = (
        ROOT / "static" / "js" / "leveling.js"
    ).read_text(encoding="utf-8")

    if template.count('data-mode="locked"') != 1:
        raise ValueError("Unexpected template mode")

    template = template.replace(
        'data-mode="locked"',
        'data-mode="simulation"',
        1
    )

    profile = json.dumps(
        load_profile(), ensure_ascii=True
    ).replace("<", "\\u003c")

    return (
        '<!doctype html>\n'
        '<html lang="de">\n<head>\n'
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta http-equiv="Content-Security-Policy" '
        'content="default-src \'none\'; script-src \'unsafe-inline\'; '
        'style-src \'unsafe-inline\'; connect-src \'none\'; '
        'form-action \'none\'; base-uri \'none\'">\n'
        '<title>Leveling – Offline-Vorschau</title>\n'
        '<style>\n'
        'body { font: 15px system-ui, sans-serif; margin: 16px; }\n'
        + css +
        '\n</style>\n</head>\n<body>\n'
        + template +
        '\n<script type="application/json" id="lv-preview-profile">'
        + profile +
        '</script>\n<script>\n'
        + javascript +
        '\n</script>\n</body>\n</html>\n'
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(build_preview(), encoding="utf-8")
    print("OFFLINE_PREVIEW_CREATED=" + str(args.output.resolve()))


if __name__ == "__main__":
    main()
