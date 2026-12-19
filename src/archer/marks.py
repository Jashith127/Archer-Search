"""The subject dot mark: a site's hue and 4x4 lit cells derived from its name.

Used wherever a favicon is missing (result badges, companion provider logos, Home shortcuts),
so a site is still recognisable by its own stable pattern.
"""
import zlib


def hue(text: str) -> int:
    return zlib.crc32(text.encode()) % 360


def dots(text: str) -> list[bool]:
    code = zlib.crc32(text.encode()) | 0x0420
    return [bool(code & (1 << index)) for index in range(16)]
