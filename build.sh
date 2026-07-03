#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC_DIR="${SRC_DIR:-"$ROOT/src"}"
OUT_DIR="${OUT_DIR:-"$ROOT/converted"}"
PYTHON="${PYTHON:-python3}"
FFMPEG="${FFMPEG:-ffmpeg}"
FFPROBE="${FFPROBE:-ffprobe}"
UPSCALE="${UPSCALE:-4}"
INTERPOLATION="${INTERPOLATION:-bicubic}"
CONCAT_FPS="${CONCAT_FPS:-30}"
CONCAT_OUTPUT="${CONCAT_OUTPUT:-"$OUT_DIR/artp_${UPSCALE}x_concat_${INTERPOLATION}.mp4"}"

require_command() {
  if ! command -v "$1" >/dev/null 2>&1; then
    echo "Missing required command: $1" >&2
    exit 1
  fi
}

require_command "$PYTHON"
require_command "$FFMPEG"
require_command "$FFPROBE"

if ! "$PYTHON" -c "import unicorn" >/dev/null 2>&1; then
  VENV="$ROOT/.venv"
  if [ ! -x "$VENV/bin/python" ]; then
    "$PYTHON" -m venv "$VENV"
  fi
  "$VENV/bin/python" -m pip install -q unicorn
  PYTHON="$VENV/bin/python"
fi

SOURCES=()
while IFS= read -r source; do
  SOURCES+=("$source")
done < <(find "$SRC_DIR" -maxdepth 1 -type f -name "*.exe" | sort)
if [ "${#SOURCES[@]}" -eq 0 ]; then
  echo "No .exe source files found in $SRC_DIR" >&2
  exit 1
fi

mkdir -p "$OUT_DIR"
TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/artp-build.XXXXXX")"
trap 'rm -rf "$TMP_DIR"' EXIT

FINAL_MP4S=()
for exe in "${SOURCES[@]}"; do
  stem="$(basename "$exe" .exe)"
  video_mp4="$TMP_DIR/${stem}.full_h261_decode.mp4"
  audio_wav="$TMP_DIR/${stem}.audio_emu.wav"
  final_mp4="$OUT_DIR/${stem}.with_audio.mp4"

  "$PYTHON" "$ROOT/convert_vmail_exe.py" --ffmpeg "$FFMPEG" --ffprobe "$FFPROBE" -o "$TMP_DIR" "$exe"
  "$PYTHON" "$ROOT/decode_vmail_audio.py" -o "$TMP_DIR" "$exe"

  "$FFMPEG" -hide_banner -loglevel warning -y \
    -i "$video_mp4" \
    -i "$audio_wav" \
    -c:v copy \
    -c:a aac \
    -b:a 32k \
    -shortest \
    -movflags +faststart \
    "$final_mp4"

  FINAL_MP4S+=("$final_mp4")
done

FFMPEG_INPUTS=()
FILTER=""
CONCAT_INPUTS=""
for index in "${!FINAL_MP4S[@]}"; do
  FFMPEG_INPUTS+=("-i" "${FINAL_MP4S[$index]}")
  FILTER+="[$index:v]scale=iw*${UPSCALE}:ih*${UPSCALE}:flags=${INTERPOLATION},setsar=1,setpts=PTS-STARTPTS[v$index];"
  FILTER+="[$index:a]aformat=sample_rates=8000:channel_layouts=mono,asetpts=PTS-STARTPTS[a$index];"
  CONCAT_INPUTS+="[v$index][a$index]"
done
FILTER+="${CONCAT_INPUTS}concat=n=${#FINAL_MP4S[@]}:v=1:a=1[vcat][a];"
FILTER+="[vcat]fps=${CONCAT_FPS}:round=near[v]"

"$FFMPEG" -hide_banner -loglevel warning -y \
  "${FFMPEG_INPUTS[@]}" \
  -filter_complex "$FILTER" \
  -map "[v]" \
  -map "[a]" \
  -c:v libx264 \
  -preset slow \
  -crf 16 \
  -pix_fmt yuv420p \
  -c:a aac \
  -b:a 32k \
  -movflags +faststart \
  "$CONCAT_OUTPUT"

echo "Wrote:"
for mp4 in "${FINAL_MP4S[@]}"; do
  echo "  $mp4"
done
echo "  $CONCAT_OUTPUT"
