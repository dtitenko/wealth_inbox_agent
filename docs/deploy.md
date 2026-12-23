# Deploy

Two Workers: `extractor/` (starts the container) and `app/` (everything else). You need a Cloudflare account on the Workers Paid plan, Docker 23 or later, Node and uv. Containers do not build or run under Wrangler on Windows, so deploy the extractor from Linux, macOS or WSL.

## 1. API token

Create a token of its own at **My Profile → API Tokens**, with *Edit* on Workers Scripts, D1, Queues, Workers R2 Storage and Containers, for this account only. Put it in the git-ignored `.env` as `CLOUDFLARE_API_TOKEN`, with `CLOUDFLARE_ACCOUNT_ID`. Load both into the shell:

```bash
set -a; . ./.env; set +a
```

## 2. Create the storage, once

The EU jurisdiction can only be chosen here; it cannot be changed later.

```bash
cd extractor && npm ci
npx wrangler d1 create wealth-inbox --jurisdiction=eu
npx wrangler r2 bucket create wealth-inbox --jurisdiction eu
npx wrangler queues create wealth-inbox-jobs --jurisdiction eu
npx wrangler queues create wealth-inbox-dead --jurisdiction eu
```

Copy the printed database ID into `database_id` in `app/wrangler.jsonc`. It is not a secret.

## 3. Extractor

```bash
cd extractor
npx wrangler deploy
npx wrangler secret put ANTHROPIC_API_KEY
```

The key must be scoped to one workspace; an organization-wide key is refused. A running container keeps the old key, so after changing it wait 5 idle minutes before running a document.

Optional tracing: also set `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` and `LANGFUSE_BASE_URL`.

## 4. App

```bash
cd app
uv sync
uv run pywrangler d1 migrations apply wealth-inbox --remote
uv run pywrangler deploy
uv run pywrangler secret put OWNER_EMAIL
```

Until step 5 is done, every page answers 403. That is intended.

## 5. Sign-in

1. In the dashboard, open the `wealth-inbox-app` Worker and turn on **Cloudflare Access** for its `workers.dev` address.
2. Limit the policy to yourself. The default, *Cloudflare Account Member*, admits every member of your account; add a **require** rule with your own email address. Never use *Emails ending in* with a public mail domain such as gmail.com.
3. Copy the application's audience tag (AUD), and set both values. The team domain is the host of the login page that a signed-out visit redirects to.

```bash
uv run pywrangler secret put ACCESS_AUD
uv run pywrangler secret put ACCESS_TEAM_DOMAIN   # <team>.cloudflareaccess.com, without https://
```

Check: signed out, the address shows the Access login. Signed in, it shows the net-worth page. Never set `DEV_LOGIN` here.

## 6. Email

1. Add your domain under **Email Routing** in the dashboard. Existing mail (MX) records for another provider block this, so use a domain without mail. A null MX record counts too.
2. Create a custom address that cannot be guessed, for example `u-` plus the output of `openssl rand -hex 8`, with the action **Send to a Worker → wealth-inbox-app**.
3. Set who may send statements, separated by commas:

```bash
uv run pywrangler secret put MAIL_SENDERS
```

Forwarding by hand sends from your own address. An automatic forwarding rule can keep the bank's address as the sender, so add that address too. A message that is not on the list, or fails DMARC, waits in the inbox as *quarantined*.

Check: send a synthetic statement from `evals/data/synthetic/` to the address. It should reach *pending review* within a minute or so. Reject it afterwards.

## Logs

Both Workers keep their logs, under **Observability** in the dashboard. A failed job shows there as `job ... will be retried`; the reason is in the container's log, under **Containers**. Our own messages contain no figures or addresses, but Cloudflare also records each request and email event, which can include document IDs and mail addresses.

Wrangler may warn that `issue_detection` is an unexpected field. The deploy still works.

## Delete everything

```bash
npx wrangler d1 delete wealth-inbox     # D1 can restore deleted rows for 30 days; deleting the database is separate
npx wrangler r2 bucket delete wealth-inbox --jurisdiction eu   # only works on an empty bucket
```
