"""Minimal Canon CR2 reader: full-size embedded JPEG, orientation, date and AF points.

CR2 (Canon DSLRs such as the 80D) is a TIFF file:
  IFD0     full-size JPEG preview (one strip), Orientation, Make, Model, ExifIFD pointer
  IFD1     small thumbnail;  IFD2  small RGB image;  IFD3  the raw data (lossless JPEG)
  ExifIFD  DateTimeOriginal, MakerNote (0x927C): Canon maker notes, holding AFInfo2 (0x0026)

Canon maker-note offsets are relative to the start of the file, so the notes are put back at
their own offset behind a TIFF header for cr3._parse_afinfo2.
Standard-library code only, like cr3.py and dng.py.
"""

from __future__ import annotations

import struct
from pathlib import Path

import cr3
from dng import (T_DATE_ORIGINAL, T_EXIF_IFD, T_MAKE, T_MODEL, T_ORIENTATION,
                 T_STRIP_BYTES, T_STRIP_OFFSETS, _Tiff)

T_MAKER_NOTE = 0x927C


def _maker_notes_as_tiff(t: _Tiff, entry) -> bytes:
    _, count, pos = entry
    buf = bytearray(pos + count)
    buf[0:2] = b"II" if t.e == "<" else b"MM"
    struct.pack_into(t.e + "HI", buf, 2, 42, pos)
    buf[pos:] = t.read(pos, count)
    return bytes(buf)


def read_cr2(path: str | Path) -> cr3.CR3Data:
    with open(path, "rb") as f:
        t = _Tiff(f)
        ifd0 = t.ifd(t.first_ifd)[0]

        offsets, lengths = t.ints(ifd0, T_STRIP_OFFSETS), t.ints(ifd0, T_STRIP_BYTES)
        if len(offsets) != 1 or len(lengths) != 1:
            raise ValueError("No full-size JPEG in IFD0; unexpected CR2 layout")
        jpeg = t.read(offsets[0], lengths[0])
        if jpeg[:2] != b"\xff\xd8":
            raise ValueError("IFD0 image is not a JPEG; unexpected CR2 layout")

        orientation = (t.ints(ifd0, T_ORIENTATION) or [1])[0]
        make, model = t.string(ifd0, T_MAKE), t.string(ifd0, T_MODEL)

        date_taken, af = None, None
        exif_off = t.ints(ifd0, T_EXIF_IFD)
        if exif_off:
            exif = t.ifd(exif_off[0])[0]
            date_taken = t.string(exif, T_DATE_ORIGINAL)
            if T_MAKER_NOTE in exif:
                # As in dng.py: if the AF data can't be read, crop the centre rather than fail.
                try:
                    af = cr3._parse_afinfo2(_maker_notes_as_tiff(t, exif[T_MAKER_NOTE]))
                except (IndexError, KeyError, ValueError, struct.error):
                    af = None

    return cr3.CR3Data(jpeg=jpeg, orientation=orientation, make=make, model=model, af=af,
                       date_taken=date_taken)
