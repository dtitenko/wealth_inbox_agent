#!/usr/bin/env bash
# Runs OpenTofu in infra/. Needs CLOUDFLARE_API_TOKEN, CLOUDFLARE_ANALYTICS_TOKEN, CLOUDFLARE_ACCOUNT_ID, GRAFANA_URL and GRAFANA_AUTH, from the environment or .env.
set -euo pipefail
cd "$(dirname "$0")/.."
if [ -f .env ]; then set -a; . ./.env; set +a; fi

export TF_VAR_account_id=$CLOUDFLARE_ACCOUNT_ID
export TF_VAR_cloudflare_analytics_token=$CLOUDFLARE_ANALYTICS_TOKEN
export AWS_ENDPOINT_URL_S3=https://$CLOUDFLARE_ACCOUNT_ID.r2.cloudflarestorage.com
# R2's S3 credentials are the API token's ID and the SHA-256 of its value.
AWS_ACCESS_KEY_ID=$(curl -fsS -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN" \
  https://api.cloudflare.com/client/v4/user/tokens/verify | sed -n 's/.*"id": *"\([0-9a-f]*\)".*/\1/p')
AWS_SECRET_ACCESS_KEY=$(printf %s "$CLOUDFLARE_API_TOKEN" | sha256sum | cut -d' ' -f1)
export AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY

exec tofu -chdir=infra "$@"
