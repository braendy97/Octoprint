"""Build a local HA app bundle from an explicit source allowlist."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import re
import shutil
import tarfile

from pathlib import Path


CORE_FILES = (
    "__init__.py",
    "contracts.py",
    "database.py",
    "labels.py",
    "products.py",
    "scoped_properties.py",
    "spools.py",
    "roll_service.py",
    "migrations/001_initial.sql",
    "migrations/002_spool_weights.sql",
    "migrations/003_qr_labels.sql",
    "migrations/004_scoped_properties.sql",
    "migrations/005_manual_inventory.sql",
)

WEB_FILES = (
    "__init__.py",
    "app.py",
    "photo.py",
    "presentation.py",
    "product_validation.py",
    "research_legacy.py",
)

TEMPLATE_FILES = (
    "Dockerfile",
    "runtime.py",
    "requirements-runtime.txt",
    "README.md",
    "DOCS.md",
    "CHANGELOG.md",
)

SECRET_PATTERNS = (
    rb"sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}",
    rb"AIza[A-Za-z0-9_-]{30,}",
    rb"gh[pousr]_[A-Za-z0-9_]{20,}",
    rb"github_pat_[A-Za-z0-9_]{20,}",
    rb"tvly-[A-Za-z0-9_-]{20,}",
    rb"-----BEGIN [A-Z ]*PRIVATE KEY-----",
)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def checked_bytes(path):
    if not path.is_file() or path.is_symlink():
        raise RuntimeError(
            "Missing or invalid source file"
        )

    raw = path.read_bytes()

    if b"\x00" in raw:
        raise RuntimeError(
            "Unexpected binary source file"
        )

    if any(
        re.search(pattern, raw)
        for pattern in SECRET_PATTERNS
    ):
        raise RuntimeError(
            "Possible embedded credential"
        )

    return raw


def validate_config(config):
    if config["slug"] != "filamentverwaltung":
        raise RuntimeError("Invalid app slug")

    if config["ingress"] is not True:
        raise RuntimeError("Ingress is required")

    if config["ingress_port"] != 8099:
        raise RuntimeError("Invalid ingress port")

    if config["backup"] != "cold":
        raise RuntimeError("Cold backup is required")

    for name in (
        "ports",
        "privileged",
        "devices",
        "map",
        "image",
    ):
        if config.get(name):
            raise RuntimeError(
                "Unexpected app access configuration"
            )

    for name in (
        "host_network",
        "docker_api",
        "homeassistant_api",
        "hassio_api",
        "auth_api",
    ):
        if config.get(name):
            raise RuntimeError(
                "Unexpected privileged integration"
            )

    for name in (
        "gemini_api_key",
        "tavily_api_key",
    ):
        if name in config.get("options", {}):
            raise RuntimeError(
                "Credential default is forbidden"
            )


def build(source_root, output, commit):
    source_root = Path(source_root).resolve()
    output = Path(output).resolve()

    if not re.fullmatch(
        r"[0-9a-f]{40}", commit
    ):
        raise ValueError("Invalid source commit")

    if output.exists():
        raise RuntimeError(
            "Output directory already exists"
        )

    if output.is_relative_to(
        source_root / "ha_package"
    ):
        raise RuntimeError(
            "Output must not enter source package"
        )

    output.mkdir(parents=True)
    target = output / "filamentverwaltung"
    target.mkdir()

    template = (
        source_root
        / "ha_package"
        / "template"
    )

    config = json.loads(
        checked_bytes(
            template / "config.template.json"
        ).decode("utf-8")
    )

    validate_config(config)

    files = {}

    for name in TEMPLATE_FILES:
        files[name] = checked_bytes(
            template / name
        )

    files["config.json"] = (
        json.dumps(
            config,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        ) + "\n"
    ).encode("utf-8")

    for prefix, names in (
        ("filament_core", CORE_FILES),
        ("filament_web", WEB_FILES),
    ):
        for name in names:
            relative = prefix + "/" + name

            files[relative] = checked_bytes(
                source_root / relative
            )

    manifest = {
        "package": "FM03-FAST-B3",
        "commit": commit,
        "version": config["version"],
        "schema_version": 5,
        "files": [
            {
                "path": name,
                "size": len(raw),
                "sha256": sha(raw),
            }
            for name, raw in sorted(
                files.items()
            )
        ],
    }

    files["bundle-manifest.json"] = (
        json.dumps(
            manifest,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        ) + "\n"
    ).encode("utf-8")

    for name, raw in sorted(files.items()):
        destination = target / name

        destination.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        destination.write_bytes(raw)

    archive = (
        output
        / "filamentverwaltung-0.1.0.tar.gz"
    )

    # Reproducible archive: fixed order, timestamps and metadata.
    with archive.open("wb") as stream:
        with gzip.GzipFile(
            filename="",
            mode="wb",
            fileobj=stream,
            mtime=0,
        ) as compressed:
            with tarfile.open(
                mode="w",
                fileobj=compressed,
                format=tarfile.PAX_FORMAT,
            ) as tar:
                for name, raw in sorted(
                    files.items()
                ):
                    info = tarfile.TarInfo(
                        "filamentverwaltung/" + name
                    )

                    info.size = len(raw)
                    info.mode = 0o644
                    info.mtime = 0
                    info.uid = 0
                    info.gid = 0

                    tar.addfile(
                        info,
                        io.BytesIO(raw),
                    )

    with tarfile.open(
        archive, "r:gz"
    ) as tar:
        members = tar.getmembers()

        if len(members) != len(files):
            raise RuntimeError(
                "Archive file count mismatch"
            )

        for member in members:
            if not member.isfile():
                raise RuntimeError(
                    "Unexpected archive member"
                )

            prefix = "filamentverwaltung/"

            if not member.name.startswith(prefix):
                raise RuntimeError(
                    "Unexpected archive path"
                )

            name = member.name[len(prefix):]
            raw = tar.extractfile(member).read()

            if raw != files[name]:
                raise RuntimeError(
                    "Archive verification failed"
                )

    summary = {
        "archive": str(archive),
        "sha256": sha(archive.read_bytes()),
        "files": len(files),
        "commit": commit,
        "version": config["version"],
        "credentials_included": False,
        "database_included": False,
        "verified": True,
    }

    (output / "release-summary.json").write_text(
        json.dumps(
            summary, indent=2
        ),
        encoding="utf-8",
    )

    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--source-root",
        required=True,
    )

    parser.add_argument(
        "--output",
        required=True,
    )

    parser.add_argument(
        "--commit",
        required=True,
    )

    args = parser.parse_args()

    result = build(
        args.source_root,
        args.output,
        args.commit,
    )

    print("BUNDLE_BUILD=PASS")
    print("BUNDLE_VERIFICATION=PASS")
    print("BUNDLE_FILES=" + str(result["files"]))
    print("BUNDLE_SHA256=" + result["sha256"])
    print("BUNDLE_ARCHIVE=" + result["archive"])
