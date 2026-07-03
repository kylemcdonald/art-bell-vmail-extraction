#!/usr/bin/env python3
"""Carve the embedded VMail media stream from the ARTP Win16 executables."""

from __future__ import annotations

import argparse
import json
import struct
from pathlib import Path


def extract(path: Path, out_dir: Path) -> dict[str, object]:
    data = path.read_bytes()
    if len(data) < 4:
        raise ValueError(f"{path}: file is too small")

    stream_offset = struct.unpack_from("<I", data, len(data) - 4)[0]
    if not 0 <= stream_offset < len(data):
        raise ValueError(f"{path}: invalid stream offset 0x{stream_offset:x}")

    footer_offset = data.find(b"VFArt Bell", stream_offset)
    if footer_offset == -1 or footer_offset <= stream_offset:
        footer_offset = len(data)

    stem = path.stem
    raw_path = out_dir / f"{stem}.vmail_raw"
    full_path = out_dir / f"{stem}.vmail_raw_with_footer"
    meta_path = out_dir / f"{stem}.json"

    raw_payload = data[stream_offset:footer_offset]
    full_payload = data[stream_offset:]
    raw_path.write_bytes(raw_payload)
    full_path.write_bytes(full_payload)

    filename_offset = data.rfind(b"TEST", footer_offset)
    original_filename = None
    if filename_offset != -1:
        original_filename = data[filename_offset : filename_offset + 14].split(b"\0", 1)[0].decode(
            "ascii", errors="replace"
        )

    meta = {
        "source": str(path),
        "stream_offset": stream_offset,
        "stream_offset_hex": f"0x{stream_offset:x}",
        "footer_offset": footer_offset if footer_offset != len(data) else None,
        "footer_offset_hex": f"0x{footer_offset:x}" if footer_offset != len(data) else None,
        "raw_payload": str(raw_path),
        "raw_payload_size": len(raw_payload),
        "full_payload_with_footer": str(full_path),
        "full_payload_with_footer_size": len(full_payload),
        "title": "VFArt Bell" if footer_offset != len(data) else None,
        "original_filename": original_filename,
        "video_notes": {
            "container": "proprietary VMail self-playing Win16 stream",
            "visible_frame_size": "176x144 QCIF",
            "dib_backing_store": "2048x288, 8-bit indexed",
            "audio_playback": "8000 Hz, 16-bit mono PCM after decoder output",
        },
    }
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return meta


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("exe", nargs="+", type=Path)
    parser.add_argument("-o", "--out-dir", type=Path, default=Path("extracted"))
    args = parser.parse_args()

    args.out_dir.mkdir(parents=True, exist_ok=True)
    for exe in args.exe:
        meta = extract(exe, args.out_dir)
        print(
            f"{exe}: wrote {meta['raw_payload']} "
            f"({meta['raw_payload_size']} bytes from {meta['stream_offset_hex']})"
        )


if __name__ == "__main__":
    main()
