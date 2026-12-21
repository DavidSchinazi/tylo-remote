"""Tiny Protocol Buffers wire-format codec.

Only what the Tylö protocol needs: varints (wire type 0), length-delimited fields (wire type 2), and
skipping of fixed32/fixed64 fields. See proto/tylo.proto for the message layout.
"""

from __future__ import annotations

from collections.abc import Iterator

VARINT = 0
FIXED64 = 1
LEN = 2
FIXED32 = 5


class DecodeError(ValueError):
    pass


def encode_varint(value: int) -> bytes:
    if value < 0:
        value &= (1 << 64) - 1
    out = bytearray()
    while True:
        b = value & 0x7F
        value >>= 7
        if value:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def decode_varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while True:
        if pos >= len(buf):
            raise DecodeError("truncated varint")
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, pos
        shift += 7
        if shift >= 64:
            raise DecodeError("varint too long")


def iter_fields(buf: bytes) -> Iterator[tuple[int, int, int | bytes]]:
    """Yields (field_number, wire_type, value). Value is an int for varints, bytes for LEN fields."""
    pos = 0
    while pos < len(buf):
        key, pos = decode_varint(buf, pos)
        field, wire_type = key >> 3, key & 7
        if field == 0:
            raise DecodeError("field number 0")
        if wire_type == VARINT:
            value, pos = decode_varint(buf, pos)
            yield field, wire_type, value
        elif wire_type == LEN:
            length, pos = decode_varint(buf, pos)
            if pos + length > len(buf):
                raise DecodeError("truncated length-delimited field")
            yield field, wire_type, buf[pos : pos + length]
            pos += length
        elif wire_type == FIXED64:
            if pos + 8 > len(buf):
                raise DecodeError("truncated fixed64")
            yield field, wire_type, int.from_bytes(buf[pos : pos + 8], "little")
            pos += 8
        elif wire_type == FIXED32:
            if pos + 4 > len(buf):
                raise DecodeError("truncated fixed32")
            yield field, wire_type, int.from_bytes(buf[pos : pos + 4], "little")
            pos += 4
        else:
            raise DecodeError(f"unsupported wire type {wire_type}")


class Message:
    """A decoded message: field number -> list of raw values, in order of appearance."""

    def __init__(self, buf: bytes = b""):
        self.fields: dict[int, list[int | bytes]] = {}
        self._types: dict[int, int] = {}
        for field, wire_type, value in iter_fields(buf):
            self.fields.setdefault(field, []).append(value)
            self._types[field] = wire_type

    def has(self, field: int) -> bool:
        return field in self.fields

    def uint(self, field: int, default: int | None = None) -> int | None:
        values = self.fields.get(field)
        if not values or not isinstance(values[-1], int):
            return default
        return values[-1]

    def bool(self, field: int, default: bool | None = None) -> bool | None:
        v = self.uint(field)
        return default if v is None else bool(v)

    def bytes(self, field: int) -> bytes | None:
        values = self.fields.get(field)
        if not values or not isinstance(values[-1], bytes):
            return None
        return values[-1]

    def string(self, field: int) -> str | None:
        b = self.bytes(field)
        return None if b is None else b.decode("utf-8", errors="replace")

    def message(self, field: int) -> Message | None:
        b = self.bytes(field)
        return None if b is None else Message(b)

    def messages(self, field: int) -> list[Message]:
        return [Message(v) for v in self.fields.get(field, []) if isinstance(v, bytes)]

    def uints(self, field: int) -> list[int]:
        """Repeated uint32, accepting both unpacked and packed encodings."""
        out: list[int] = []
        for v in self.fields.get(field, []):
            if isinstance(v, int):
                out.append(v)
            else:
                pos = 0
                while pos < len(v):
                    n, pos = decode_varint(v, pos)
                    out.append(n)
        return out

    def utf16(self, field: int) -> str | None:
        if field not in self.fields:
            return None
        return decode_utf16_units(self.uints(field))


class Writer:
    def __init__(self) -> None:
        self._buf = bytearray()

    def uint(self, field: int, value: int | None) -> Writer:
        if value is not None:
            self._buf += encode_varint(field << 3 | VARINT)
            self._buf += encode_varint(int(value))
        return self

    def bool(self, field: int, value: bool | None) -> Writer:
        return self.uint(field, None if value is None else int(bool(value)))

    def raw(self, field: int, data: bytes | None) -> Writer:
        if data is not None:
            self._buf += encode_varint(field << 3 | LEN)
            self._buf += encode_varint(len(data))
            self._buf += data
        return self

    def string(self, field: int, value: str | None) -> Writer:
        return self.raw(field, None if value is None else value.encode("utf-8"))

    def message(self, field: int, inner: Writer | bytes | None) -> Writer:
        if inner is None:
            return self
        return self.raw(field, inner.to_bytes() if isinstance(inner, Writer) else inner)

    def utf16(self, field: int, text: str | None) -> Writer:
        """Writes text as unpacked repeated uint32 UTF-16 code units, like the panel does."""
        if text is not None:
            for unit in encode_utf16_units(text):
                self.uint(field, unit)
        return self

    def to_bytes(self) -> bytes:
        return bytes(self._buf)


def encode_utf16_units(text: str) -> list[int]:
    data = text.encode("utf-16-le")
    return [int.from_bytes(data[i : i + 2], "little") for i in range(0, len(data), 2)]


def decode_utf16_units(units: list[int]) -> str:
    data = b"".join((u & 0xFFFF).to_bytes(2, "little") for u in units)
    return data.decode("utf-16-le", errors="replace")
