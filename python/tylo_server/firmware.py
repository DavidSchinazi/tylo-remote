"""Reads the version out of an ESP-IDF application image, so uploads need no manual version entry."""

from __future__ import annotations

import hashlib
import re

IMAGE_MAGIC = 0xE9
APP_DESC_OFFSET = 0x20  # 24-byte image header + 8-byte first segment header.
APP_DESC_MAGIC = 0xABCD5432


class FirmwareError(ValueError):
    pass


def _cstr(data: bytes) -> str:
    return data.split(b"\0", 1)[0].decode("ascii", errors="replace")


def inspect_image(data: bytes) -> dict:
    """Returns {version, project, idf, sha256, size} or raises FirmwareError."""
    if len(data) < 0x100 or data[0] != IMAGE_MAGIC:
        raise FirmwareError("not an ESP32 application image (bad magic byte)")
    desc = data[APP_DESC_OFFSET:]
    if int.from_bytes(desc[0:4], "little") != APP_DESC_MAGIC:
        raise FirmwareError("no ESP-IDF application descriptor found")
    # esp_app_desc_t: magic, secure_version, reserv1[2], version[32], project_name[32], time[16],
    # date[16], idf_ver[32], app_elf_sha256[32], ...
    version = _cstr(desc[16:48])
    project = _cstr(desc[48:80])
    idf = _cstr(desc[112:144])
    if not re.fullmatch(r"[0-9A-Za-z._+-]{1,31}", version):
        raise FirmwareError(f"unusable version string {version!r}")
    return {"version": version, "project": project, "idf": idf, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
