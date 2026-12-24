# Deploy

Steps 1 to 6 set up an account, once. After that, merging to `main` deploys: see [Releases](#releases).

Two Workers: `extractor/` (starts the container) and `app/` (everything else). You need a Cloudflare account on the Workers Paid plan, Docker 23 or later, Node, uv and OpenTofu. Containers do not build or run under Wrangler on Windows, so deploy the extractor from Linux, macOS or WSL.

## 1. API token

Create a token of its own at **My Profile → API Tokens**, with *Edit* on Workers Scripts, D1, Queues, Workers R2 Storage and Containers, for this account only. Put it in the git-ignored `.env` as `CLOUDFLARE_API_TOKEN`, with `CLOUDFLARE_ACCOUNT_ID`. Load both into the shell:

```bash
set -a; . ./.env; set +a
```

## 2. Storage

[OpenTofu](https://opentofu.org) manages the database, the bucket and the two queues, in `infra/`. Its state is in an R2 bucket. `scripts/tofu.sh` runs it with the credentials from `.env`:

```bash
scripts/tofu.sh init
scripts/tofu.sh plan
scripts/tofu.sh apply
```

The EU jurisdiction can only be chosen at creation. Changing it, or a name, would replace the resource and lose its data, so `prevent_destroy` blocks that. It does not protect a resource whose whole block is removed: read the plan before merging.

For another account, before `init`: create an R2 bucket for the state and put its name in `infra/versions.tf`, and remove the `import` blocks from `infra/storage.tf`. After `apply`, copy the new database ID (`scripts/tofu.sh state show cloudflare_d1_database.ledger`) into `database_id` in `app/wrangler.jsonc`. It is not a secret.

## 3. Extractor

```bash
cd extractor && npm ci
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

## Releases

A push to `main` runs the checks, then applies `infra/`, deploys the extractor, applies the D1 migrations and deploys the app. The first failure stops the rest. Pull requests show the OpenTofu plan in the log of the `infra` job.

CI reads the token and the account ID from the GitHub environment `production`. Give it a token of its own, with the permissions from step 1:

```bash
gh secret set CLOUDFLARE_API_TOKEN --env production
gh variable set CLOUDFLARE_ACCOUNT_ID --env production
```

The Worker secrets from steps 3 to 6 stay in Cloudflare; a deploy keeps them.

- **Migrations run before the new app is live**, so each one must also work with the version still running.
- **To roll back,** revert the commit on `main`. That restores the code, not the database.

## Logs

Both Workers keep their logs, under **Observability** in the dashboard. A failed job shows there as `job ... will be retried`; the reason is in the container's log, under **Containers**. Our own messages contain no figures or addresses, but Cloudflare also records each request and email event, which can include document IDs and mail addresses.

Wrangler may warn that `issue_detection` is an unexpected field. The deploy still works.

## Delete everything

First turn off the `deploy` job, or the next push creates the storage again.

```bash
npx wrangler d1 delete wealth-inbox     # D1 can restore deleted rows for 30 days; deleting the database is separate
npx wrangler r2 bucket delete wealth-inbox --jurisdiction eu   # only works on an empty bucket
```
