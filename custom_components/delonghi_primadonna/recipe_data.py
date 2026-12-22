"""Decoders for the recipe answers 0xA3, 0xA6 and 0xB0.

Layouts follow the app's answer dispatcher (C2442d.L(), u0() and X() in
APK v4.9.6) and DEBUG_NOTES.md. Nothing requests these answers yet; they
are decoded when they arrive (for instance after a request made through
the debug input), kept on the device and logged, as groundwork for
reading recipes from the machine instead of hard-coding them.

A frame is ``d0 <len> <answer id> <f0> ...payload... <crc hi> <crc lo>``.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# Recipe tags sent as 16-bit big-endian values; every other tag is one
# byte. The app takes this from the server's parameter list (a length
# above 1); DEBUG_NOTES.md lists the same three: coffee (0x01),
# milk (0x09) and hot water (0x0f) quantities.
WIDE_TAGS = frozenset({0x01, 0x09, 0x0F})

# Bytes before the payload and after it (the CRC)
_HEADER = 4
_CRC = 2


@dataclass(frozen=True)
class RecipeRange:
    """Minimum, default and maximum of one recipe tag (0xB0)."""

    minimum: int
    default: int
    maximum: int


@dataclass
class RecipeChecksums:
    """Checksums of the recipe data held by the machine (0xA3)."""

    # One checksum of the recipe quantities per profile
    quantities: list[int] = field(default_factory=list)
    custom_recipes: int = 0
    names: int = 0


def _u16(data: bytes, pos: int) -> int:
    return (data[pos] << 8) | data[pos + 1]


def parse_recipe_checksums(data: bytes) -> RecipeChecksums | None:
    """Decode a 0xA3 answer.

    One u16 per profile, then the checksum of the custom recipes and the
    checksum of the names. The number of profiles is whatever the frame
    holds (the app takes it from the machine model).
    """
    if len(data) < _HEADER + 4 + _CRC or data[2] != 0xA3:
        return None
    payload = data[_HEADER:len(data) - _CRC]
    profiles = (len(payload) - 4) // 2
    if profiles < 0:
        return None
    tail = profiles * 2
    return RecipeChecksums(
        quantities=[_u16(payload, 2 * i) for i in range(profiles)],
        custom_recipes=_u16(payload, tail),
        names=_u16(payload, tail + 2),
    )


def parse_recipe_quantities(
    data: bytes,
) -> tuple[int, int, dict[int, int]] | None:
    """Decode a 0xA6 answer into (profile, beverage, {tag: value}).

    Bytes 4 and 5 are the profile and the beverage id, followed by one
    tag/value pair per ingredient; the value is 16 bit for wide tags.
    """
    if len(data) < _HEADER + 2 + _CRC or data[2] != 0xA6:
        return None
    end = len(data) - _CRC
    values: dict[int, int] = {}
    pos = _HEADER + 2
    while pos + 1 < end:
        tag = data[pos]
        if tag in WIDE_TAGS:
            if pos + 3 > end:
                break
            values[tag] = _u16(data, pos + 1)
            pos += 3
        else:
            values[tag] = data[pos + 1]
            pos += 2
    return data[4], data[5], values


def parse_recipe_ranges(
    data: bytes,
) -> tuple[int, dict[int, RecipeRange]] | None:
    """Decode a 0xB0 answer into (beverage, {tag: RecipeRange}).

    Byte 4 is the beverage id, followed by one tag/minimum/default/maximum
    group per tag; wide tags carry 16-bit values.
    """
    if len(data) < _HEADER + 1 + _CRC or data[2] != 0xB0:
        return None
    end = len(data) - _CRC
    ranges: dict[int, RecipeRange] = {}
    pos = _HEADER + 1
    while pos < end:
        tag = data[pos]
        if tag in WIDE_TAGS:
            if pos + 7 > end:
                break
            ranges[tag] = RecipeRange(
                _u16(data, pos + 1),
                _u16(data, pos + 3),
                _u16(data, pos + 5),
            )
            pos += 7
        else:
            if pos + 4 > end:
                break
            ranges[tag] = RecipeRange(
                data[pos + 1], data[pos + 2], data[pos + 3]
            )
            pos += 4
    return data[4], ranges
