#!/usr/bin/env bash
# Download a direct film link into <out> right away (signed links expire): follows redirects, resumes, retries.
# usage: fetch_url.sh <url> <out>     exit 0 = file there (not an HTML page); 3 = a web page (try yt-dlp);
#        4 = expired / gone / refused (Persian reason in <out>.why); 1 = other failure
set -uo pipefail
URL=$1; OUT=$2; mkdir -p "$(dirname "$OUT")"; rm -f "$OUT.why"
DIR=$(cd "$(dirname "$0")" && pwd)
P=$(python3 "$DIR/url_check.py" "$URL"); rc=$?
echo "probe: $P"
# the file's own name (Content-Disposition or URL, only with a media extension) names the delivered files
echo "$P" | python3 -c "import sys,json,os;sys.path.insert(0,'$DIR');import out_name as O;n=json.load(sys.stdin).get('name') or '';print(n if os.path.splitext(n)[1].lower() in O.MEDIA_EXT else '')" > "$OUT.name" 2>/dev/null || true
[ -s "$OUT.name" ] || rm -f "$OUT.name"
KIND=$(echo "$P" | python3 -c "import sys,json;print(json.load(sys.stdin).get('kind',''))" 2>/dev/null || echo error)
case "$KIND" in
  expired|notfound|denied|toobig)
    echo "$P" | python3 -c "import sys,json;sys.path.insert(0,'$DIR');import url_check as U;print(U.message(json.load(sys.stdin))[1])" > "$OUT.why"
    exit 4 ;;
  page) exit 3 ;;
esac
start=$(date +%s)
ok=0
for attempt in 1 2 3 4 5; do
  if command -v aria2c >/dev/null; then
    aria2c -c -x 8 -s 8 -k 8M --max-tries=8 --retry-wait=5 --timeout=60 --connect-timeout=30 --file-allocation=none \
      --auto-file-renaming=false --allow-overwrite=true --summary-interval=60 --console-log-level=warn \
      -U "Mozilla/5.0 filmsubs/1.0" -d "$(dirname "$OUT")" -o "$(basename "$OUT")" "$URL" && ok=1
  else
    curl -L --fail -C - --retry 8 --retry-all-errors --retry-delay 5 --connect-timeout 30 -sS \
      -A "Mozilla/5.0 filmsubs/1.0" -o "$OUT" "$URL" && ok=1
  fi
  [ $ok = 1 ] && break
  # a signature that expired mid-download cannot be resumed
  P=$(python3 "$DIR/url_check.py" "$URL"); K=$(echo "$P" | python3 -c "import sys,json;print(json.load(sys.stdin).get('kind',''))" 2>/dev/null)
  if [ "$K" = expired ] || [ "$K" = notfound ] || [ "$K" = denied ]; then
    echo "$P" | python3 -c "import sys,json;sys.path.insert(0,'$DIR');import url_check as U;print(U.message(json.load(sys.stdin))[1])" > "$OUT.why"
    exit 4
  fi
  echo "download attempt $attempt failed; resuming"; sleep $((attempt * 5))
done
[ $ok = 1 ] && [ -s "$OUT" ] || { echo "download failed" ; echo "⚠️ دانلود لینک بعد از چند بار تلاش کامل نشد. سرور فایل قطع و وصل می‌شد؛ دوباره بفرست یا لینک دیگه‌ای بده." > "$OUT.why"; exit 1; }
if head -c 600 "$OUT" | tr 'A-Z' 'a-z' | grep -q -e '<!doctype html' -e '<html'; then
  echo "got an HTML page, not a file"; rm -f "$OUT"; exit 3
fi
sz=$(stat -c %s "$OUT"); t=$(( $(date +%s) - start ))
echo "downloaded $sz bytes in ${t}s ($(( sz / (t > 0 ? t : 1) / 1000000 )) MB/s)"
