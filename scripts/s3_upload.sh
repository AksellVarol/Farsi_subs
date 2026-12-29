#!/usr/bin/env bash
# usage: s3_upload.sh <server 5|6> files...  -> prints one presigned 12h link per file
set -euo pipefail
srv=$1; shift
case "$srv" in
  5) KEY="$TIGRIS_KEY"; E=https://t3.storage.dev; export AWS_DEFAULT_REGION=auto ;;
  6) KEY="$YEAP_KEY";   E=https://slc1.s3.yeapcloud.com; export AWS_DEFAULT_REGION=slc1 ;;
esac
export AWS_ACCESS_KEY_ID="${KEY%%:*}" AWS_SECRET_ACCESS_KEY="${KEY#*:}"
if [ "$srv" = 5 ]; then B=directly-link-$(echo -n "$AWS_ACCESS_KEY_ID" | sha1sum | cut -c1-8)
  aws s3api head-bucket --bucket "$B" --endpoint-url $E >/dev/null 2>&1 || aws s3api create-bucket --bucket "$B" --endpoint-url $E >/dev/null
else B=$(aws s3api list-buckets --endpoint-url $E --query 'Buckets[0].Name' --output text); fi
[ -n "$B" ] && [ "$B" != None ] || { echo "no bucket" >&2; exit 1; }
# remove files older than 12h so free storage never fills
cut=$(date -u -d '-12 hours' +%Y-%m-%dT%H:%M:%S)
aws s3api list-objects-v2 --bucket "$B" --endpoint-url $E --query "Contents[?LastModified<'$cut'].Key" --output text 2>/dev/null \
  | tr '\t' '\n' | grep -v '^None$' | while read -r k; do [ -n "$k" ] && aws s3 rm "s3://$B/$k" --endpoint-url $E >/dev/null || true; done || true
d=$(date +%s)$RANDOM
for f in "$@"; do
  n=$(basename "$f")
  cd_hdr=$(python3 -c "import sys,urllib.parse as u;n=sys.argv[1];a=n.encode('ascii','replace').decode().replace('?','_').replace('\"','');print(f'attachment; filename=\"{a}\"; filename*=UTF-8\'\'{u.quote(n)}')" "$n")
  k="$d/$(python3 -c "import sys,urllib.parse as u;print(u.quote(sys.argv[1]))" "$n")"
  aws s3 cp "$f" "s3://$B/$k" --endpoint-url $E --content-disposition "$cd_hdr" --only-show-errors >&2
  aws s3 presign "s3://$B/$k" --endpoint-url $E --expires-in 43200
  # online-play link (inline presign) for one video/audio file; needs boto3, skipped quietly without it
  if [ "$#" = 1 ]; then
    python3 "$(dirname "$0")/s3_presign_inline.py" "$E" "$B" "$k" "$n" > play.txt 2>/dev/null || rm -f play.txt
    [ -s play.txt ] || rm -f play.txt
  fi
done
