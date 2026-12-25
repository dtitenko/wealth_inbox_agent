# Deploy

Steps 1 to 8 set up an account, once. After that, merging to `main` deploys: see [Releases](#releases).

Three Workers: `extractor/` (starts the container), `assistant-worker/` (the MCP server; its code is in `app/src/`) and `app/` (everything else). You need a Cloudflare account on the Workers Paid plan, Docker 23 or later, Node, uv and OpenTofu. Containers do not build or run under Wrangler on Windows, so deploy the extractor from Linux, macOS or WSL.

## 1. API token

Create a token of its own at **My Profile → API Tokens**, with *Edit* on Workers Scripts, D1, Queues, Workers R2 Storage and Containers, for this account only. Put it in the git-ignored `.env` as `CLOUDFLARE_API_TOKEN`, with `CLOUDFLARE_ACCOUNT_ID`. Load both into the shell:

```bash
set -a; . ./.env; set +a
```

## 2. Grafana

A dashboard and two alerts, on [Grafana Cloud](https://grafana.com/products/cloud/)'s free plan. OpenTofu creates them, but not the account or the connection from Cloudflare:

1. Create an account and a stack in an **EU region**.
2. In the stack, under **Administration → Users and access → Service accounts**, create an account with the *Admin* role and add a token (`glsa_...`). *Editor* is not enough: it cannot read the folder it creates. Put the token in `.env` as `GRAFANA_AUTH`, and the stack's address (`https://<stack>.grafana.net`) as `GRAFANA_URL`.
3. In the Grafana Cloud portal, open **OpenTelemetry → Configure** on the stack and create a token (`glc_...`). Note the endpoint and the instance ID. The wizard's connection test looks for traces, so it fails here; ignore it.
4. In the Cloudflare dashboard, under **Observability → Destinations**, add a *logs* destination named exactly `grafana-logs`: the endpoint followed by `/v1/logs`, with the header `Authorization` set to `Basic ` plus the base64 of `<instance ID>:<token>`. The bare token gives *Bad Request*.
5. In Cloudflare, create a second API token with only *Account Analytics: Read*, for this account only. Put it in `.env` as `CLOUDFLARE_ANALYTICS_TOKEN`. Grafana uses it to query requests, CPU and memory, so do not reuse the token from step 1, which can edit. OpenTofu also keeps it in its state, in the private R2 bucket.
6. In Grafana, under **Alerting → Contact points**, put your address in the default contact point and press **Test**.

Check that the Loki data source has the UID `grafanacloud-logs` (it is in the address of its settings page). `infra/grafana.tf` and `infra/dashboard.json` refer to it.

## 3. Storage and dashboard

[OpenTofu](https://opentofu.org) manages the database, the bucket, the two queues, the dashboard and the alerts, in `infra/`. Its state is in an R2 bucket. `scripts/tofu.sh` runs it with the credentials from `.env`:

```bash
scripts/tofu.sh init
scripts/tofu.sh plan
scripts/tofu.sh apply
```

The EU jurisdiction can only be chosen at creation. Changing it, or a name, would replace the resource and lose its data, so `prevent_destroy` blocks that. It does not protect a resource whose whole block is removed: read the plan before merging.

For another account, before `init`: create an R2 bucket for the state and put its name in `infra/versions.tf`, and remove the `import` blocks from `infra/storage.tf`. After `apply`, copy the new database ID (`scripts/tofu.sh state show cloudflare_d1_database.ledger`) into `database_id` in `app/wrangler.jsonc`. It is not a secret.

## 4. Extractor

```bash
cd extractor && npm ci
npx wrangler deploy
npx wrangler secret put ANTHROPIC_API_KEY
```

The key must be scoped to one workspace; an organization-wide key is refused. A running container keeps the old key, so after changing it wait 5 idle minutes before running a document.

Optional tracing: also set `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` and `LANGFUSE_BASE_URL`.

## 5. App

```bash
cd app
uv sync
uv run pywrangler d1 migrations apply wealth-inbox --remote
uv run pywrangler deploy
uv run pywrangler secret put OWNER_EMAIL
```

Until step 6 is done, every page answers 403. That is intended.

## 6. Sign-in

1. In the dashboard, open the `wealth-inbox-app` Worker and turn on **Cloudflare Access** for its `workers.dev` address.
2. Limit the policy to yourself. The default, *Cloudflare Account Member*, admits every member of your account; add a **require** rule with your own email address. Never use *Emails ending in* with a public mail domain such as gmail.com.
3. Copy the application's audience tag (AUD), and set both values. The team domain is the host of the login page that a signed-out visit redirects to.

```bash
uv run pywrangler secret put ACCESS_AUD
uv run pywrangler secret put ACCESS_TEAM_DOMAIN   # <team>.cloudflareaccess.com, without https://
```

Check: signed out, the address shows the Access login. Signed in, it shows the net-worth page. Never set `DEV_LOGIN` here.

## 7. Email

1. Add your domain under **Email Routing** in the dashboard. Existing mail (MX) records for another provider block this, so use a domain without mail. A null MX record counts too.
2. Create a custom address that cannot be guessed, for example `u-` plus the output of `openssl rand -hex 8`, with the action **Send to a Worker → wealth-inbox-app**.
3. Set who may send statements, separated by commas:

```bash
uv run pywrangler secret put MAIL_SENDERS
```

Forwarding by hand sends from your own address. An automatic forwarding rule can keep the bank's address as the sender, so add that address too. A message that is not on the list, or fails DMARC, waits in the inbox as *quarantined*.

Check: send a synthetic statement from `evals/data/synthetic/` to the address. It should reach *pending review* within a minute or so. Reject it afterwards.

## 8. AI assistants

The MCP server lets Claude read approved balances and propose new ones, which wait in the review queue. Whatever an assistant reads goes to the company that runs it.

1. Deploy it, and set the owner and the team domain to the same values as in steps 5 and 6:

```bash
cd assistant-worker
uv sync
uv run pywrangler deploy
uv run pywrangler secret put OWNER_EMAIL
uv run pywrangler secret put ACCESS_TEAM_DOMAIN
```

2. In the dashboard, open the `wealth-inbox-assistant` Worker and turn on **Cloudflare Access** for its `workers.dev` address. Limit the policy to yourself, as in step 6. It must be its own Access application, so that a web session does not work here.
3. In **Zero Trust → Access controls → Applications**, edit that application. Under **Advanced settings**, turn on **Managed OAuth**. Allow only the redirect URI `https://claude.ai/api/mcp/auth_callback`. Turn off *localhost* and *loopback* clients, unless you use Claude Code, which needs both.
4. Copy this application's audience tag. It is not the one from step 6.

```bash
uv run pywrangler secret put ACCESS_AUD
```

5. In Claude, under **Customize → Connectors**, add a custom connector with the address `https://wealth-inbox-assistant.<subdomain>.workers.dev/mcp`.

Check: signed out, `curl -i -X POST` to that address answers 401 with a `WWW-Authenticate` header. In Claude, ask for your net worth and compare it with the web page. Then ask it to add a balance: it should wait in the review queue, and change nothing until you approve it. Until all secrets are set, the Worker refuses everyone. Never set `DEV_LOGIN` here.

To disconnect, remove the connector in Claude and turn off Managed OAuth.

## Releases

A push to `main` runs the checks, then applies `infra/`, deploys the extractor, applies the D1 migrations and deploys the app and the assistant. The first failure stops the rest. Pull requests show the OpenTofu plan in the log of the `infra` job.

CI reads its credentials from the GitHub environment `production`. Give it tokens of its own, with the permissions from steps 1 and 2:

```bash
gh secret set CLOUDFLARE_API_TOKEN --env production
gh secret set CLOUDFLARE_ANALYTICS_TOKEN --env production
gh variable set CLOUDFLARE_ACCOUNT_ID --env production
gh secret set GRAFANA_AUTH --env production
gh variable set GRAFANA_URL --env production
```

The Worker secrets from steps 4 to 8 stay in Cloudflare; a deploy keeps them.

- **Migrations run before the new app is live**, so each one must also work with the version still running.
- **To roll back,** revert the commit on `main`. That restores the code, not the database.

## Logs and alerts

The app's logs also go to Grafana, where the **Wealth inbox** dashboard counts extracted and failed documents, retries and refused sign-ins. An alert is sent when a job has used up its retries. The dashboard and that alert search for the text of the log lines, so change them together.

Check: upload a synthetic statement. Within several minutes *Documents extracted* goes up by one.

The dashboard also shows requests, errors, CPU and memory for both Workers and the container. Grafana does not store these: it queries Cloudflare each time, which keeps about 90 days for Workers and 32 for containers, and answers for at most 32 days at once. A second alert is sent when Cloudflare stops a request at its CPU or memory limit. The app normally uses 110 to 125 of its 128 MB, so there is no alert for coming close.

Both Workers keep their logs, under **Observability** in the dashboard. A failed job shows there as `job ... will be retried`; the reason is in the container's log, under **Containers**. Our own messages contain job IDs but no figures or addresses. Cloudflare can also record each request and email event, with document IDs and mail addresses. That is off for the app (`invocation_logs`), because its logs leave Cloudflare.

Wrangler may warn that `issue_detection` is an unexpected field. The deploy still works.

## Delete everything

First turn off the `deploy` job, or the next push creates the storage again. Delete the Grafana stack in its portal, and the `grafana-logs` destination and the analytics token in Cloudflare.

```bash
npx wrangler d1 delete wealth-inbox     # D1 can restore deleted rows for 30 days; deleting the database is separate
npx wrangler r2 bucket delete wealth-inbox --jurisdiction eu   # only works on an empty bucket
```
