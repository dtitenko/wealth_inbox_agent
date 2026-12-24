# The logs arrive through the Cloudflare destination "grafana-logs", which has no OpenTofu resource: see docs/deploy.md.

resource "grafana_folder" "app" {
  title = "Wealth inbox"
}

resource "grafana_dashboard" "app" {
  folder      = grafana_folder.app.uid
  config_json = file("${path.module}/dashboard.json")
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
}
