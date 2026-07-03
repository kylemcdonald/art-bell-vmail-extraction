#!/usr/bin/env python3
"""Decode Smith Micro VMail 18-byte audio records to 8 kHz PCM WAV.

The audio codec lives inside the Win16 VMail player.  This script runs only
the original decoder routines under Unicorn after applying the small set of
loader relocations needed by the audio path.
"""

from __future__ import annotations

import argparse
import struct
import sys
import wave
from pathlib import Path

try:
    from unicorn import Uc, UcError, UC_ARCH_X86, UC_MODE_16
    from unicorn.x86_const import (
        UC_X86_REG_AX,
        UC_X86_REG_BP,
        UC_X86_REG_CS,
        UC_X86_REG_DS,
        UC_X86_REG_ES,
        UC_X86_REG_GS,
        UC_X86_REG_IP,
        UC_X86_REG_SP,
        UC_X86_REG_SS,
    )
except ImportError as exc:  # pragma: no cover - exercised manually.
    raise SystemExit("decode_vmail_audio.py requires unicorn: python3 -m pip install unicorn") from exc


VIDEO_RECORD = 0x56
AUDIO_RECORD = 0x41
AUDIO_RECORD_BYTES = 18
PCM_BYTES_PER_AUDIO_RECORD = 480
SAMPLE_RATE = 8000

CODE_SEG = 0x1000
DATA_SEG = 0x3000
STOP_SEG = 0x5000
CODE_BASE = CODE_SEG << 4
DATA_BASE = DATA_SEG << 4
STOP_BASE = STOP_SEG << 4
STACK_SP = 0xF000
INPUT_OFF = 0xE000

CALL_SITES = (
    0xD961,
    0xDAC5,
    0xDB09,
    0xDBB1,
    0xDBDE,
    0xDBE9,
    0xDBF7,
    0xDC05,
    0xDC14,
    0xDC22,
    0xDC30,
    0xDC72,
    0xDCAC,
    0xDCC7,
    0xDDE3,
    0xDDF7,
    0xDE03,
    0xDE80,
    0xDE96,
    0xDEAB,
    0xDEBC,
    0xDEE6,
    0xDF95,
    0xDFD9,
    0xE2B1,
    0xE2CB,
    0xE2DD,
    0xE2ED,
    0xE30A,
    0xE31A,
    0xE330,
)

DATA_SEG_IMMEDIATE_SITES = (0x614D,)


def read_u16(data: bytes | bytearray, offset: int) -> int:
    return struct.unpack_from("<H", data, offset)[0]


def write_u16(mu: Uc, offset: int, value: int) -> None:
    mu.mem_write(DATA_BASE + offset, struct.pack("<H", value & 0xFFFF))


def write_u32(mu: Uc, offset: int, value: int) -> None:
    mu.mem_write(DATA_BASE + offset, struct.pack("<I", value & 0xFFFFFFFF))


def extract_payload(exe: Path) -> bytes:
    data = exe.read_bytes()
    if len(data) < 4:
        raise ValueError(f"{exe}: too small to contain a VMail stream footer")

    stream_offset = struct.unpack_from("<I", data, len(data) - 4)[0]
    if stream_offset >= len(data):
        raise ValueError(f"{exe}: invalid stream offset 0x{stream_offset:x}")

    footer_offset = data.find(b"VFArt Bell", stream_offset)
    if footer_offset == -1 or footer_offset <= stream_offset:
        footer_offset = len(data)
    return data[stream_offset:footer_offset]


def demux_audio_records(payload: bytes) -> bytes:
    pos = 0
    audio_chunks: list[bytes] = []
    while pos < len(payload):
        record_type = payload[pos]
        if record_type == VIDEO_RECORD:
            size = 64
        elif record_type == AUDIO_RECORD:
            size = AUDIO_RECORD_BYTES
        else:
            break

        end = pos + 1 + size
        if end > len(payload):
            break

        if record_type == AUDIO_RECORD:
            audio_chunks.append(payload[pos + 1 : end])
        pos = end
    return b"".join(audio_chunks)


def load_ne_code_and_data(exe: Path) -> tuple[bytearray, bytearray]:
    data = exe.read_bytes()
    ne_offset = struct.unpack_from("<I", data, 0x3C)[0]
    segment_table = read_u16(data, ne_offset + 0x22)
    segment_count = read_u16(data, ne_offset + 0x1C)
    alignment_shift = read_u16(data, ne_offset + 0x32)
    segments: list[tuple[int, int]] = []

    for index in range(segment_count):
        raw_offset, raw_length, _flags, _minimum = struct.unpack_from(
            "<HHHH", data, ne_offset + segment_table + index * 8
        )
        length = raw_length or 0x10000
        segments.append((raw_offset << alignment_shift, length))

    if len(segments) < 9:
        raise ValueError(f"{exe}: expected at least 9 NE segments")

    code_offset, code_length = segments[0]
    data_offset, data_length = segments[8]
    return (
        bytearray(data[code_offset : code_offset + code_length]),
        bytearray(data[data_offset : data_offset + data_length]),
    )


class VMailAudioDecoder:
    def __init__(self, exe: Path) -> None:
        code, data = load_ne_code_and_data(exe)
        self.mu = Uc(UC_ARCH_X86, UC_MODE_16)

        for site in CALL_SITES:
            if code[site] != 0x9A:
                raise ValueError(f"{exe}: expected far call opcode at code offset 0x{site:x}")
            struct.pack_into("<H", code, site + 3, CODE_SEG)

        for site in DATA_SEG_IMMEDIATE_SITES:
            struct.pack_into("<H", code, site, DATA_SEG)

        for base in (0x00000, CODE_BASE, DATA_BASE, STOP_BASE, 0x100000):
            self.mu.mem_map(base, 0x10000)
        self.mu.mem_write(CODE_BASE, bytes(code))
        self.mu.mem_write(DATA_BASE, bytes(data) + b"\0" * (0x10000 - len(data)))
        self.mu.mem_write(STOP_BASE, b"\xF4")

        self.call_far(0xD942, (0x120, INPUT_OFF, DATA_SEG))
        write_u16(self.mu, 0x7FDA, 1)
        write_u16(self.mu, 0x7FDC, 0)

    def call_far(self, offset: int, args: tuple[int, ...] = ()) -> int:
        stack = bytearray(struct.pack("<HH", 0, STOP_SEG))
        for arg in args:
            stack.extend(struct.pack("<H", arg & 0xFFFF))

        self.mu.mem_write(DATA_BASE + STACK_SP, bytes(stack))
        for register in (UC_X86_REG_DS, UC_X86_REG_ES, UC_X86_REG_SS, UC_X86_REG_GS):
            self.mu.reg_write(register, DATA_SEG)
        self.mu.reg_write(UC_X86_REG_CS, CODE_SEG)
        self.mu.reg_write(UC_X86_REG_IP, offset)
        self.mu.reg_write(UC_X86_REG_SP, STACK_SP)
        self.mu.reg_write(UC_X86_REG_BP, 0)

        try:
            self.mu.emu_start(CODE_BASE + offset, STOP_BASE + 1)
        except UcError as exc:
            cs = self.mu.reg_read(UC_X86_REG_CS)
            ip = self.mu.reg_read(UC_X86_REG_IP)
            raise RuntimeError(f"decoder emulation failed at {cs:04x}:{ip:04x}: {exc}") from exc
        return self.mu.reg_read(UC_X86_REG_AX) & 0xFFFF

    def decode_frame(self, frame: bytes) -> bytes:
        if len(frame) != AUDIO_RECORD_BYTES:
            raise ValueError(f"audio frame is {len(frame)} bytes, expected {AUDIO_RECORD_BYTES}")

        self.mu.mem_write(DATA_BASE + INPUT_OFF, frame)
        write_u16(self.mu, 0x6F54, AUDIO_RECORD_BYTES)
        write_u16(self.mu, 0x710E, 0)
        write_u16(self.mu, 0x7FCE, 0)
        write_u16(self.mu, 0x7108, 0)
        write_u16(self.mu, 0x76D8, 0)
        write_u16(self.mu, 0x6F5C, 0)
        write_u16(self.mu, 0xB942, 0)
        write_u16(self.mu, 0xC0F6, 0)
        write_u32(self.mu, 0x7FC2, 0)
        write_u32(self.mu, 0x7FD2, 0)

        result = self.call_far(0xDAE8)
        if result != 1:
            raise RuntimeError(f"audio decoder returned unexpected status {result}")
        return bytes(self.mu.mem_read(DATA_BASE + 0x7FE8, PCM_BYTES_PER_AUDIO_RECORD))

    def decode_stream(self, audio_records: bytes) -> bytes:
        if len(audio_records) % AUDIO_RECORD_BYTES:
            raise ValueError("compressed audio length is not a whole number of VMail audio records")

        pcm = bytearray()
        for offset in range(0, len(audio_records), AUDIO_RECORD_BYTES):
            pcm.extend(self.decode_frame(audio_records[offset : offset + AUDIO_RECORD_BYTES]))
        return bytes(pcm)


def write_wav(path: Path, pcm: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(pcm)


def decode_exe(exe: Path, out_dir: Path) -> Path:
    audio_records = demux_audio_records(extract_payload(exe))
    if not audio_records:
        raise ValueError(f"{exe}: no VMail audio records found")

    decoder = VMailAudioDecoder(exe)
    pcm = decoder.decode_stream(audio_records)
    wav_path = out_dir / f"{exe.stem}.audio_emu.wav"
    write_wav(wav_path, pcm)
    duration = len(pcm) / 2 / SAMPLE_RATE
    print(f"{exe}: decoded {len(audio_records) // AUDIO_RECORD_BYTES} frames -> {wav_path} ({duration:.2f}s)")
    return wav_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("exe", nargs="+", type=Path, help="VMail self-playing EXE")
    parser.add_argument("-o", "--out-dir", type=Path, default=Path("converted"), help="output directory")
    args = parser.parse_args(argv)

    for exe in args.exe:
        decode_exe(exe, args.out_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
