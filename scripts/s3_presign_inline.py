"""Second presigned URL that plays in the browser: response-content-disposition=inline + a media content type.
usage: s3_presign_inline.py <endpoint> <bucket> <key> <filename>   (AWS_* env as for the upload) -> prints the URL"""
import mimetypes, os, sys
import boto3
from botocore.config import Config
ep, bucket, key, name = sys.argv[1:5]
ctype = mimetypes.guess_type(name)[0] or ""
ext = os.path.splitext(name)[1].lower()
ctype = {".mkv": "video/x-matroska", ".m4a": "audio/mp4", ".opus": "audio/ogg"}.get(ext, ctype)
if not ctype.startswith(("video/", "audio/")):
    sys.exit(0)   # not playable: no play link
s3 = boto3.client("s3", endpoint_url=ep, region_name=os.environ.get("AWS_DEFAULT_REGION", "auto"),
                  config=Config(signature_version="s3v4", s3={"addressing_style": "path"}))
print(s3.generate_presigned_url("get_object", ExpiresIn=43200, Params={
    "Bucket": bucket, "Key": key, "ResponseContentDisposition": "inline", "ResponseContentType": ctype}))
