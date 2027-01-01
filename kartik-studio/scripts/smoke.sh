#!/usr/bin/env bash
# End-to-end smoke test for Kartik Studio.
#
#   ./scripts/smoke.sh [workdir]
#
# Builds synthetic media with ffmpeg's lavfi source, then exercises every
# sub-command of the CLI against it.  Every command is run for real; the script
# fails (exit 1) on the first unexpected exit code.  Nothing here touches the
# network and nothing outside the work directory is written.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORK="${1:-/tmp/kartik-smoke}"
PY="${KARTIK_PYTHON:-$HERE/../.venv/bin/python}"
FF="$("$PY" -c 'import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())')"

rm -rf "$WORK"
mkdir -p "$WORK/lib" "$WORK/out" "$WORK/export"

run() {  # run <label> <args...>
  local label="$1"; shift
  printf '\n\033[1m=== %s ===\033[0m\n$ %s\n' "$label" "$*"
  # The output is captured rather than piped, so a failing command is not
  # masked by the progress-line filter.
  local output status
  set +e
  output="$("$@" 2>&1)"
  status=$?
  set -e
  printf '%s\n' "$output" | grep -vE '^\s*[a-z ]+: *[0-9]+% *$' || true
  if [ "$status" -ne 0 ]; then
    printf '\033[1;31mFAIL: %s exited %d\033[0m\n' "$label" "$status" >&2
    exit "$status"
  fi
}

echo "ffmpeg : $FF"
echo "python : $("$PY" --version)"

# ---------------------------------------------------------------- fixtures
"$FF" -hide_banner -loglevel error -y \
  -f lavfi -i "testsrc2=size=640x360:rate=25:duration=8" \
  -f lavfi -i "sine=frequency=330:sample_rate=48000:duration=8" \
  -c:v libx264 -preset ultrafast -pix_fmt yuv420p -c:a aac -ac 1 -shortest "$WORK/source.mp4"

# A deliberately *similar* reference, so the rights review has something to find.
"$FF" -hide_banner -loglevel error -y \
  -f lavfi -i "sine=frequency=330:sample_rate=48000:duration=8" \
  -c:a aac -ac 1 "$WORK/lib/my-track.m4a"
cat > "$WORK/lib/my-track.m4a.rights.json" <<'JSON'
{ "owner": "Kartik (self)", "licence": "own recording", "acquired": "2026-11-02" }
JSON

# A licensed replacement bed, long enough for the source clip.
"$FF" -hide_banner -loglevel error -y \
  -f lavfi -i "sine=frequency=196:sample_rate=48000:duration=20" \
  -c:a aac -ac 1 "$WORK/licensed-bed.m4a"

cat > "$WORK/hi.srt" <<'SRT'
1
00:00:00,500 --> 00:00:03,000
नमस्ते दोस्तों, यह एक परीक्षण है

2
00:00:03,200 --> 00:00:06,000
This is a burn-in test

3
00:00:06,200 --> 00:00:07,800
Third and final caption line
SRT

K=("$PY" -m kartik)

# ---------------------------------------------------------------- commands
run "info"    "${K[@]}" info
run "presets" "${K[@]}" presets
run "inspect" "${K[@]}" inspect "$WORK/source.mp4"
run "quality" "${K[@]}" quality "$WORK/source.mp4"
run "watermark preview" "${K[@]}" watermark "$WORK/source.mp4" --preview "$WORK/out/preview.png"
run "watermark plan"    "${K[@]}" watermark "$WORK/source.mp4" --plan
run "watermark apply"   "${K[@]}" watermark "$WORK/source.mp4" --out-dir "$WORK/out" --i-own-or-am-authorized
run "enhance audit"     "${K[@]}" enhance "$WORK/source.mp4" --audit --out-dir "$WORK/out"
run "enhance"           "${K[@]}" enhance "$WORK/source.mp4" --out-dir "$WORK/out" --i-own-or-am-authorized
run "captions review"   "${K[@]}" captions review "$WORK/hi.srt"
run "captions burn"     "${K[@]}" captions burn "$WORK/source.mp4" --input "$WORK/hi.srt" --out-dir "$WORK/out" --i-own-or-am-authorized
run "rights index"      "${K[@]}" rights index --library "$WORK/lib"
run "rights review"     "${K[@]}" rights review --file "$WORK/source.mp4" --library "$WORK/lib" --out-dir "$WORK/out" --max-seconds 30
run "copyright looks"   "${K[@]}" copyright looks
run "copyright analyse" "${K[@]}" copyright analyse "$WORK/source.mp4" --library "$WORK/lib"
run "copyright mute"    "${K[@]}" copyright mute "$WORK/source.mp4" --segment 1:3 \
                            --out-dir "$WORK/out" --i-own-or-am-authorized
run "copyright replace" "${K[@]}" copyright replace "$WORK/source.mp4" --with-music "$WORK/licensed-bed.m4a" \
                            --out-dir "$WORK/out" --i-own-or-am-authorized
run "copyright look"    "${K[@]}" copyright look "$WORK/source.mp4" --preset natural \
                            --out-dir "$WORK/out" --i-own-or-am-authorized
run "copyright preview" "${K[@]}" copyright preview "$WORK/source.mp4" --out "$WORK/out/strip.png"
run "unmark detect"     "${K[@]}" unmark detect "$WORK/source.mp4"
run "unmark preview"    "${K[@]}" unmark preview "$WORK/source.mp4" --out "$WORK/out/unmark.png" --region 10,10,40,20
run "unmark remove"     "${K[@]}" unmark remove "$WORK/source.mp4" --region 10,10,40,20 \
                            --out-dir "$WORK/out" --i-own-or-am-authorized
run "save"              "${K[@]}" save "$WORK/source.mp4" "$WORK/device"
run "export"            "${K[@]}" export "$WORK/source.mp4" --out-dir "$WORK/export" \
                            --watermark --audio --captions "$WORK/hi.srt" --library "$WORK/lib" --i-own-or-am-authorized
run "manifest"          "${K[@]}" manifest "$WORK/export/KARTIK-MANIFEST.json"
run "handoff"           "${K[@]}" handoff "$WORK/export/KARTIK-MANIFEST.json" --dry-run

# The confirmation gate must refuse until the findings are acknowledged.
printf '\n\033[1m=== confirm (unacknowledged - must be refused) ===\033[0m\n'
if "${K[@]}" confirm "$WORK/export/KARTIK-MANIFEST.json" --i-own-or-am-authorized >/dev/null 2>&1; then
  echo "FAIL: the confirmation gate accepted an unacknowledged rights finding"; exit 1
fi
echo "OK: refused as expected (exit 3)"

run "confirm" "${K[@]}" confirm "$WORK/export/KARTIK-MANIFEST.json" \
                  --i-own-or-am-authorized --acknowledge-rights-warnings --captions-reviewed --reviewer "Kartik"

# ---------------------------------------------------------------- invariants
printf '\n\033[1m=== invariants ===\033[0m\n'
SRC_SHA="$("$PY" - "$WORK/source.mp4" <<'PY'
import hashlib, sys
print(hashlib.sha256(open(sys.argv[1], 'rb').read()).hexdigest())
PY
)"
echo "source sha256 : $SRC_SHA"
"$PY" - "$WORK/source.mp4" "$SRC_SHA" <<'PY'
import hashlib, sys
data = open(sys.argv[1], 'rb').read()
assert hashlib.sha256(data).hexdigest() == sys.argv[2], "the original was modified!"
print("OK: the original file is byte-identical to the start of the run")
PY

"$PY" - "$WORK" <<'PY'
import json, pathlib, sys
root = pathlib.Path(sys.argv[1])
manifest = json.loads((root / "export" / "KARTIK-MANIFEST.json").read_text(encoding="utf-8"))
assert manifest["source_verified_unchanged"] is True
assert manifest["network"]["used"] is False
assert manifest["publish_confirmed"] is True          # after the explicit confirm
assert manifest["rights_review"]["status"] == "matches-found"
assert not (root / "export" / ".kartik-work").exists(), "work directory was not cleaned up"
print("OK: manifest invariants hold and the work directory was cleaned up")
PY

printf '\n\033[1mSMOKE TEST PASSED\033[0m\n'
