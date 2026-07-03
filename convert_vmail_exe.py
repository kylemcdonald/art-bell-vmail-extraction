#!/usr/bin/env python3
"""Convert Smith Micro VMail self-playing EXEs to MP4 video.

The embedded VMail stream is a simple record stream:

* 0x56 ("V") + 64 bytes of H.261 video payload
* 0x41 ("A") + 18 bytes of compressed audio payload

Only the video codec is converted here.  The audio frames use the old VMail
audio codec and are preserved as a compressed bytestream for reference.

VMail numbers QCIF H.261 GOBs as 1, 2, 3.  Standards-compliant QCIF H.261
decoders such as FFmpeg expect 1, 3, 5, because QCIF occupies the left column
of the CIF GOB grid.  The converter rewrites only those 4-bit GOB IDs.
"""

from __future__ import annotations

import argparse
import json
import shutil
import struct
import subprocess
from pathlib import Path


AUDIO_FRAME_SECONDS = 0.03
VIDEO_RECORD = 0x56
AUDIO_RECORD = 0x41


def run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, check=True, text=True, capture_output=True)


def find_ffmpeg(explicit: str | None, name: str) -> str:
    if explicit:
        return explicit
    for candidate in (f"/opt/homebrew/bin/{name}", name):
        resolved = shutil.which(candidate) if "/" not in candidate else candidate
        if resolved and Path(resolved).exists():
            return resolved
    raise FileNotFoundError(f"could not find {name}")


def extract_payload(exe: Path) -> tuple[bytes, dict[str, object]]:
    data = exe.read_bytes()
    if len(data) < 4:
        raise ValueError(f"{exe}: too small to contain a VMail footer")

    stream_offset = struct.unpack_from("<I", data, len(data) - 4)[0]
    if stream_offset >= len(data):
        raise ValueError(f"{exe}: invalid stream offset 0x{stream_offset:x}")

    footer_offset = data.find(b"VFArt Bell", stream_offset)
    if footer_offset == -1 or footer_offset <= stream_offset:
        footer_offset = len(data)

    payload = data[stream_offset:footer_offset]
    meta = {
        "source": str(exe),
        "stream_offset": stream_offset,
        "stream_offset_hex": f"0x{stream_offset:x}",
        "footer_offset": footer_offset if footer_offset != len(data) else None,
        "footer_offset_hex": f"0x{footer_offset:x}" if footer_offset != len(data) else None,
        "payload_size": len(payload),
    }
    return payload, meta


def demux_records(payload: bytes) -> tuple[bytes, bytes, list[tuple[int, str]], int]:
    pos = 0
    video_chunks: list[bytes] = []
    audio_chunks: list[bytes] = []
    records: list[tuple[int, str]] = []

    while pos < len(payload):
        record_type = payload[pos]
        if record_type == VIDEO_RECORD:
            size = 64
            label = "V"
        elif record_type == AUDIO_RECORD:
            size = 18
            label = "A"
        else:
            break

        end = pos + 1 + size
        if end > len(payload):
            break

        chunk = payload[pos + 1 : end]
        if record_type == VIDEO_RECORD:
            video_chunks.append(chunk)
        else:
            audio_chunks.append(chunk)
        records.append((pos, label))
        pos = end

    return b"".join(video_chunks), b"".join(audio_chunks), records, pos


def get_bits(data: bytes | bytearray, bit: int, count: int) -> int:
    value = 0
    for shift in range(count):
        index = bit + shift
        value = (value << 1) | ((data[index >> 3] >> (7 - (index & 7))) & 1)
    return value


def set_bits(data: bytearray, bit: int, count: int, value: int) -> None:
    for shift in range(count):
        index = bit + shift
        mask = 1 << (7 - (index & 7))
        if (value >> (count - 1 - shift)) & 1:
            data[index >> 3] |= mask
        else:
            data[index >> 3] &= ~mask


def patch_vmail_h261_gobs(video: bytes) -> tuple[bytes, int]:
    patched = bytearray(video)
    patch_count = 0

    for bit in range((len(patched) * 8) - 20):
        if get_bits(patched, bit, 16) != 1:
            continue
        gob_number = get_bits(patched, bit + 16, 4)
        if gob_number == 2:
            set_bits(patched, bit + 16, 4, 3)
            patch_count += 1
        elif gob_number == 3:
            set_bits(patched, bit + 16, 4, 5)
            patch_count += 1

    return bytes(patched), patch_count


def count_h261_frames(ffprobe: str, video_path: Path) -> int:
    result = run(
        [
            ffprobe,
            "-hide_banner",
            "-loglevel",
            "error",
            "-count_frames",
            "-f",
            "h261",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=nb_read_frames",
            "-of",
            "default=nw=1:nk=1",
            str(video_path),
        ]
    )
    value = result.stdout.strip()
    return int(value) if value and value != "N/A" else 0


def convert_video(
    ffmpeg: str,
    video_path: Path,
    mp4_path: Path,
    fps: float,
) -> None:
    run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "warning",
            "-y",
            "-f",
            "h261",
            "-i",
            str(video_path),
            "-an",
            "-vf",
            f"setpts=N/({fps:.8f}*TB)",
            "-r",
            f"{fps:.8f}",
            "-c:v",
            "libx264",
            "-preset",
            "slow",
            "-crf",
            "18",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(mp4_path),
        ]
    )


def convert_one(exe: Path, out_dir: Path, ffmpeg: str, ffprobe: str) -> dict[str, object]:
    payload, meta = extract_payload(exe)
    video, audio, records, parsed_size = demux_records(payload)
    if not video:
        raise ValueError(f"{exe}: no VMail video records found")
    patched_video, gob_patch_count = patch_vmail_h261_gobs(video)

    stem = exe.stem
    raw_payload_path = out_dir / f"{stem}.vmail_records.bin"
    original_h261_path = out_dir / f"{stem}.vmail_gob123.h261"
    h261_path = out_dir / f"{stem}.h261"
    audio_path = out_dir / f"{stem}.audio18.bin"
    records_path = out_dir / f"{stem}.records.tsv"
    mp4_path = out_dir / f"{stem}.mp4"
    full_mp4_path = out_dir / f"{stem}.full_h261_decode.mp4"
    meta_path = out_dir / f"{stem}.conversion.json"

    raw_payload_path.write_bytes(payload[:parsed_size])
    original_h261_path.write_bytes(video)
    h261_path.write_bytes(patched_video)
    audio_path.write_bytes(audio)
    records_path.write_text("offset\ttype\n" + "\n".join(f"{offset}\t{kind}" for offset, kind in records) + "\n")

    frame_count = count_h261_frames(ffprobe, h261_path)
    audio_records = sum(1 for _, kind in records if kind == "A")
    video_records = sum(1 for _, kind in records if kind == "V")
    duration_seconds = audio_records * AUDIO_FRAME_SECONDS if audio_records else frame_count / 7.5
    fps = frame_count / duration_seconds if duration_seconds and frame_count else 7.5

    convert_video(ffmpeg, h261_path, mp4_path, fps)
    convert_video(ffmpeg, h261_path, full_mp4_path, fps)

    meta.update(
        {
            "parsed_record_bytes": parsed_size,
            "ignored_trailing_bytes": len(payload) - parsed_size,
            "video_records": video_records,
            "audio_records": audio_records,
            "h261_bytes": len(video),
            "h261_gob_id_patches": gob_patch_count,
            "audio18_bytes": len(audio),
            "h261_frames": frame_count,
            "assumed_audio_frame_seconds": AUDIO_FRAME_SECONDS,
            "derived_duration_seconds": duration_seconds,
            "derived_video_fps": fps,
            "outputs": {
                "mp4": str(mp4_path),
                "full_h261_decode_mp4": str(full_mp4_path),
                "h261": str(h261_path),
                "original_vmail_gob123_h261": str(original_h261_path),
                "compressed_audio_records": str(audio_path),
                "records": str(records_path),
                "parsed_payload": str(raw_payload_path),
            },
            "notes": [
                "MP4 output is silent; the 18-byte A records are a proprietary VMail audio codec.",
                "VMail QCIF H.261 GOB IDs were rewritten from 1,2,3 to standard 1,3,5 so FFmpeg places all three 48-pixel bands.",
                "The original unpatched H.261 payload is retained as original_vmail_gob123_h261.",
            ],
        }
    )
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return meta


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("exe", nargs="+", type=Path)
    parser.add_argument("-o", "--out-dir", type=Path, default=Path("converted"))
    parser.add_argument("--ffmpeg")
    parser.add_argument("--ffprobe")
    args = parser.parse_args()

    ffmpeg = find_ffmpeg(args.ffmpeg, "ffmpeg")
    ffprobe = find_ffmpeg(args.ffprobe, "ffprobe")
    args.out_dir.mkdir(parents=True, exist_ok=True)

    for exe in args.exe:
        meta = convert_one(exe, args.out_dir, ffmpeg, ffprobe)
        outputs = meta["outputs"]
        print(
            f"{exe}: wrote {outputs['mp4']} "
            f"({meta['h261_frames']} frames at {meta['derived_video_fps']:.4f} fps)"
        )


if __name__ == "__main__":
    main()
