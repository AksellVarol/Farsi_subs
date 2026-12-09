#!/usr/bin/env bash
set -e
SRC="$1"; CRF="${2:-23}"
NAME="film-fa.mp4"
FONTS="fonts"
[ -d /usr/share/fonts/truetype/vazirmatn ] && FONTS="/usr/share/fonts/truetype/vazirmatn"
VF="subtitles=out/_fa.ass:fontsdir=$FONTS"
# scale subtitles to the real video size is handled by libass (PlayRes 1920x1080)
if ! ffmpeg -y -v warning -stats -i "$SRC" -map 0:v:0 -map 0:a:0 -vf "$VF" \
     -c:v libx264 -preset veryfast -crf "$CRF" -pix_fmt yuv420p -c:a copy -movflags +faststart "out/$NAME"; then
  ffmpeg -y -v warning -stats -i "$SRC" -map 0:v:0 -map 0:a:0 -vf "$VF" \
     -c:v libx264 -preset veryfast -crf "$CRF" -pix_fmt yuv420p -c:a aac -b:a 192k -movflags +faststart "out/$NAME"
fi
rm -f out/_fa.ass out/_en.srt out/_audio.wav
ls -lh out
