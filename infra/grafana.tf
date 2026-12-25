# The logs arrive through the Cloudflare destination "grafana-logs", which has no OpenTofu resource: see docs/deploy.md.

resource "grafana_folder" "app" {
  title = "Wealth inbox"
}

variable "cloudflare_analytics_token" {
  type      = string
  sensitive = true

  # Unset, it would replace the working token with an empty one.
  validation {
    condition     = var.cloudflare_analytics_token != ""
    error_message = "Set CLOUDFLARE_ANALYTICS_TOKEN: see docs/deploy.md, step 2."
  }
}

# Requests, CPU and memory. Cloudflare cannot export these, so Grafana queries them. The token is stored in the state.
resource "grafana_data_source" "cloudflare" {
  uid  = "cloudflare-metrics"
  name = "Cloudflare metrics"
  type = "yesoreyeram-infinity-datasource"

  json_data_encoded = jsonencode({
    auth_method  = "bearerToken"
    allowedHosts = ["https://api.cloudflare.com"]
  })
  secure_json_data_encoded = jsonencode({ bearerToken = var.cloudflare_analytics_token })
}

resource "grafana_dashboard" "app" {
  folder      = grafana_folder.app.uid
  config_json = replace(file("${path.module}/dashboard.json"), "ACCOUNT_ID", var.account_id)
}

# Goes to the stack's default contact point, so no address is stored here.
resource "grafana_rule_group" "app" {
  name             = "wealth-inbox"
  folder_uid       = grafana_folder.app.uid
  interval_seconds = 60

  rule {
    name          = "A document could not be extracted"
    condition     = "A"
    for           = "0s"
    no_data_state = "OK" # no matching log line means nothing failed

    annotations = {
      summary = "A job used up its retries. Open the inbox and choose Run again."
    }

    data {
      ref_id         = "A"
      query_type     = "instant"
      datasource_uid = "grafanacloud-logs"

      # Wide enough for logs that arrive a few minutes late.
      relative_time_range {
        from = 1800
        to   = 0
      }

      model = jsonencode({
        refId     = "A"
        queryType = "instant"
        expr      = "sum(count_over_time({service_name=\"wealth-inbox-app\"} |= \"failed: gave_up\" [30m])) > 0"
      })
    }
  }

  rule {
    name           = "A Worker hit its CPU or memory limit"
    condition      = "A"
    for            = "0s"
    no_data_state  = "OK"       # no matching run
    exec_err_state = "KeepLast" # Cloudflare's API being down is not a limit

    annotations = {
      summary = "Cloudflare stopped a request. See CPU and memory on the Wealth inbox dashboard."
    }

    data {
      ref_id         = "A"
      datasource_uid = grafana_data_source.cloudflare.uid

      relative_time_range {
        from = 1800
        to   = 0
      }

      # The three names are from Cloudflare's docs, which do not say which one this API uses.
      model = jsonencode({
        refId  = "A"
        type   = "graphql"
        source = "url"
        format = "table"
        parser = "backend"
        url    = "https://api.cloudflare.com/client/v4/graphql"
        url_options = {
          method             = "POST"
          body_type          = "graphql"
          body_content_type  = "application/json"
          body_graphql_query = <<-EOT
            { viewer { accounts(filter: {accountTag: "${var.account_id}"}) {
              workersInvocationsAdaptive(limit: 1, filter: {
                datetime_geq: "$${__timeFrom:date:iso}", datetime_leq: "$${__timeTo:date:iso}",
                scriptName_in: ["wealth-inbox-app", "wealth-inbox-extractor", "wealth-inbox-assistant"],
                status_in: ["exceededMemory", "exceededCpu", "exceededResources"]
              }) { sum { requests } }
            } } }
          EOT
        }
        root_selector = "data.viewer.accounts[0].workersInvocationsAdaptive"
        columns       = [{ selector = "sum.requests", text = "requests", type = "number" }]
      })
    }
  }
}
