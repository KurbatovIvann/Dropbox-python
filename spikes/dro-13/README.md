# DRO-13 spike: is the signed Content-Length of a presigned PUT enforced?

Throwaway script for [DRO-13](https://linear.app/showzy-v2/issue/DRO-13). Not part of the app and
not run by `make check` or CI. The results and the decision live in the Linear issue.

`presigned_put_size.py` presigns a PUT for exactly 1 MiB with `ContentLength` in the signature
(`X-Amz-SignedHeaders: content-length;host`) and then tries to upload a different size: honest
2 MiB, honest 0.5 MiB, 2 MiB chunked without `Content-Length`, and a raw socket that claims 1 MiB
but sends 2 MiB. Case 6 is a baseline with no signed length. It prints the response and the size
that was actually stored, then deletes every test object.

## Local MinIO (`make services-up`)

```sh
S3_ENDPOINT=http://127.0.0.1:9000 S3_ACCESS_KEY=dbx S3_SECRET_KEY=dbx-local-only \
S3_BUCKET=dbx-local S3_REGION=us-east-1 \
uv run --no-project --with boto3 python spikes/dro-13/presigned_put_size.py
```

## Cloudflare R2 (`dbx-preview` only)

Use the preview token (`dbx-preview-app`), never the production one. Read the secret without
echoing it, so it does not land in the shell history:

```sh
read -r S3_ACCESS_KEY; read -rs S3_SECRET_KEY; export S3_ACCESS_KEY S3_SECRET_KEY
S3_ENDPOINT=https://49276fd4d6b30c86d5f5d066739fb2e0.r2.cloudflarestorage.com \
S3_BUCKET=dbx-preview S3_REGION=auto \
uv run --no-project --with boto3 python spikes/dro-13/presigned_put_size.py
```

Temporary R2 credentials (`POST /accounts/{id}/r2/temp-access-credentials`, scoped to
`dbx-preview` and the `spike-dro-13/` prefix) also work: set `S3_SESSION_TOKEN` as well.

The script prints only the endpoint host, bucket, signed header names, status codes and sizes.
