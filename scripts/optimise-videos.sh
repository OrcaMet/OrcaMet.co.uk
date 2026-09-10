#!/usr/bin/env bash
# Re-encode the two hero videos and generate their poster frames.
# Requires ffmpeg:  winget install Gyan.FFmpeg   (then reopen your terminal)
#
# Run from the repo root:  bash scripts/optimise-videos.sh
#
# Targets ~2-3 MB per clip (down from 27 MB / 23 MB) by capping width at
# 1280px, trimming to 15s and encoding at CRF 30. Also emits .webm (VP9),
# which the <source> tags will prefer once these files exist.
set -euo pipefail
cd "$(dirname "$0")/.."

for name in turbines weatheruk; do
  src="assets/videos/${name}.mp4"
  [ -f "$src" ] || { echo "missing $src"; exit 1; }
  echo "==> $name"

  # Poster frame from 1s in (avoids a black first frame)
  ffmpeg -y -loglevel error -ss 1 -i "$src" -frames:v 1 \
    -vf "scale=1280:-2" -q:v 4 "assets/videos/${name}-first-frame.jpg"

  # H.264 fallback -- muted hero loop, so drop the audio track entirely
  ffmpeg -y -loglevel error -i "$src" -t 15 -an \
    -vf "scale='min(1280,iw)':-2" \
    -c:v libx264 -profile:v high -crf 30 -preset slow \
    -pix_fmt yuv420p -movflags +faststart \
    "assets/videos/${name}.opt.mp4"
  mv "assets/videos/${name}.opt.mp4" "$src"

  # VP9 -- typically another 25-35% smaller
  ffmpeg -y -loglevel error -i "$src" -an \
    -c:v libvpx-vp9 -crf 36 -b:v 0 -row-mt 1 \
    "assets/videos/${name}.webm"

  ls -lh "assets/videos/${name}".{mp4,webm} "assets/videos/${name}-first-frame.jpg"
done

cat <<'MSG'

Done. Now re-add the webm sources and posters that were removed as dead links.
In index.html (turbines) and how-we-work.html + services.html (weatheruk):

    <video autoplay loop muted playsinline
           poster="assets/videos/NAME-first-frame.jpg">
      <source src="assets/videos/NAME.webm" type="video/webm" />
      <source src="assets/videos/NAME.mp4" type="video/mp4" />
    </video>
MSG
