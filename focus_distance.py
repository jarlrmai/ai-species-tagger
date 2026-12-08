"""Canon focus distance (subject distance) for CR2, CR3 and DNG files, for the Lightroom plugin.

Canon raws have no EXIF SubjectDistance tag, so Lightroom shows none for them. Canon keeps the
lens's focus distance range in its maker notes instead: FileInfo (0x0093) entries 20 and 21,
FocusDistanceUpper and FocusDistanceLower, in centimetres (older bodies: ShotInfo (0x0004)
entries 19 and 20). We report the upper value, as DxO PureRAW does when it writes a DNG's
SubjectDistance. 65535 means infinity; 0 means the lens didn't report one.

Only the metadata is read, not the image data, so this is quick even for many files.

Usage:
  python focus_distance.py --list paths.txt --out distances.json
  python focus_distance.py 1J2A3101.CR3 IMG_8458.CR2

The output maps each path to metres, "inf", or null (no distance, or not a Canon file).
Standard-library code only, like cr3.py.
"""

from __future__ import annotations

import argparse
import json
import math
import struct
import sys
from pathlib import Path

import cr2
import cr3
import dng

T_SHOT_INFO, T_FILE_INFO = 0x0004, 0x0093
INFINITY_RAW = 65535


def _uint16s(tiff: bytes, endian: str, entry) -> tuple[int, ...]:
    raw = cr3._tiff_value_bytes(tiff, endian, entry)
    return struct.unpack(f"{endian}{len(raw) // 2}H", raw[:len(raw) // 2 * 2])


def distance_from_maker_notes(tiff: bytes) -> float | None:
    """Metres (math.inf for infinity) from Canon maker notes laid out as a TIFF, or None."""
    endian, entries = cr3._tiff_ifd0(tiff)
    for tag, index in ((T_FILE_INFO, 20), (T_SHOT_INFO, 19)):
        if tag in entries:
            values = _uint16s(tiff, endian, entries[tag])
            if index < len(values) and values[index]:
                raw = values[index]
                return math.inf if raw == INFINITY_RAW else raw / 100
    return None


def _cr3_maker_notes(path: Path) -> bytes | None:
    with open(path, "rb") as f:
        moov = cr3._find_moov(f)

    def walk(start, end):
        for btype, p0, p1 in cr3._boxes(moov, start, end):
            if btype == b"uuid" and moov[p0:p0 + 16] == cr3.CANON_UUID:
                for ctype, c0, c1 in cr3._boxes(moov, p0 + 16, p1):
                    if ctype == b"CMT3":
                        return moov[c0:c1]
            elif btype in cr3.CONTAINERS:
                found = walk(p0, p1)
                if found:
                    return found
        return None

    return walk(0, len(moov))


def _cr2_maker_notes(path: Path) -> bytes | None:
    with open(path, "rb") as f:
        t = dng._Tiff(f)
        exif_off = t.ints(t.ifd(t.first_ifd)[0], dng.T_EXIF_IFD)
        if not exif_off:
            return None
        exif = t.ifd(exif_off[0])[0]
        if cr2.T_MAKER_NOTE not in exif:
            return None
        return cr2._maker_notes_as_tiff(t, exif[cr2.T_MAKER_NOTE])


def _dng_maker_notes(path: Path) -> bytes | None:
    with open(path, "rb") as f:
        t = dng._Tiff(f)
        ifd0 = t.ifd(t.first_ifd)[0]
        if dng.T_DNG_PRIVATE not in ifd0:
            return None
        return dng._maker_notes_as_tiff(t.value_bytes(ifd0[dng.T_DNG_PRIVATE]))


MAKER_NOTES = {".cr3": _cr3_maker_notes, ".cr2": _cr2_maker_notes, ".dng": _dng_maker_notes}


def focus_distance(path: str | Path) -> float | None:
    """Metres, math.inf, or None if the file has no Canon focus distance we can read."""
    path = Path(path)
    reader = MAKER_NOTES.get(path.suffix.lower())
    if reader is None:
        return None
    try:
        notes = reader(path)
        return distance_from_maker_notes(notes) if notes else None
    except (OSError, IndexError, KeyError, ValueError, struct.error):
        return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("paths", nargs="*", help="CR2/CR3/DNG files")
    ap.add_argument("--list", type=Path, help="UTF-8 text file with one path per line")
    ap.add_argument("--out", type=Path, help="write the JSON here instead of to stdout")
    args = ap.parse_args()

    paths = list(args.paths)
    if args.list:
        paths += [line.strip() for line in args.list.read_text(encoding="utf-8-sig").splitlines()
                  if line.strip()]

    result = {}
    for p in paths:
        d = focus_distance(p)
        result[p] = "inf" if d == math.inf else d
    text = json.dumps(result, ensure_ascii=False, indent=1)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
