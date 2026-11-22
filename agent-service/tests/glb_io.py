"""Test helper: read and write the JSON chunk of a GLB (glTF binary) without touching its buffers.

GLB layout: a 12-byte header (magic, version, total length), then chunks of
(length, type, data). The first chunk is JSON, padded with spaces to 4 bytes;
the optional second chunk is the binary buffer.
"""

import json
import struct
from typing import Any

MAGIC = b"glTF"
JSON_CHUNK = 0x4E4F534A  # "JSON"
BIN_CHUNK = 0x004E4942  # "BIN\0"
_HEADER = struct.Struct("<4sII")
_CHUNK = struct.Struct("<II")


class GlbError(ValueError):
    """The bytes are not a GLB file this code can read."""


def read_glb(data: bytes) -> tuple[dict[str, Any], bytes]:
    """Split a GLB into its parsed JSON and its raw binary chunk (b"" if none)."""
    if len(data) < _HEADER.size + _CHUNK.size:
        raise GlbError("too short to be a GLB")
    magic, _version, total = _HEADER.unpack_from(data, 0)
    if magic != MAGIC or total > len(data):
        raise GlbError("not a GLB file")
    json_len, json_type = _CHUNK.unpack_from(data, _HEADER.size)
    if json_type != JSON_CHUNK:
        raise GlbError("the first GLB chunk is not JSON")
    start = _HEADER.size + _CHUNK.size
    tree = json.loads(data[start:start + json_len])
    rest = start + json_len
    if rest + _CHUNK.size > total:
        return tree, b""
    bin_len, bin_type = _CHUNK.unpack_from(data, rest)
    if bin_type != BIN_CHUNK:
        raise GlbError("the second GLB chunk is not binary")
    begin = rest + _CHUNK.size
    return tree, data[begin:begin + bin_len]


def _pad(chunk: bytes, filler: bytes) -> bytes:
    return chunk + filler * (-len(chunk) % 4)


def write_glb(tree: dict[str, Any], binary: bytes) -> bytes:
    """Build a GLB from a glTF JSON tree and a binary chunk."""
    json_chunk = _pad(json.dumps(tree, separators=(",", ":")).encode("utf-8"), b" ")
    parts = [_CHUNK.pack(len(json_chunk), JSON_CHUNK), json_chunk]
    if binary:
        bin_chunk = _pad(binary, b"\x00")
        parts += [_CHUNK.pack(len(bin_chunk), BIN_CHUNK), bin_chunk]
    body = b"".join(parts)
    return _HEADER.pack(MAGIC, 2, _HEADER.size + len(body)) + body
