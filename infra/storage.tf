# Changing a name or jurisdiction replaces the resource and loses its data; prevent_destroy blocks that,
# but not the removal of a whole resource block.
# The Workers, queue consumers and D1 migrations belong to Wrangler: see app/ and extractor/.

variable "account_id" {
  type = string
}

resource "cloudflare_d1_database" "ledger" {
  account_id       = var.account_id
  name             = "wealth-inbox"
  jurisdiction     = "eu"
  read_replication = { mode = "disabled" }

  lifecycle {
    prevent_destroy = true
  }
}

resource "cloudflare_r2_bucket" "files" {
  account_id   = var.account_id
  name         = "wealth-inbox"
  jurisdiction = "eu"

  lifecycle {
    prevent_destroy = true
  }
}

resource "cloudflare_queue" "jobs" {
  account_id   = var.account_id
  queue_name   = "wealth-inbox-jobs"
  jurisdiction = "eu"

  lifecycle {
    prevent_destroy = true
  }
}

resource "cloudflare_queue" "dead" {
  account_id   = var.account_id
  queue_name   = "wealth-inbox-dead"
  jurisdiction = "eu"

  lifecycle {
    prevent_destroy = true
  }
}

# All four were created by hand before OpenTofu. Remove these blocks to deploy to another account.
import {
  to = cloudflare_d1_database.ledger
  id = "${var.account_id}/386bc438-16ea-4451-85f7-c7ca7298d6c5"
}

import {
  to = cloudflare_r2_bucket.files
  id = "${var.account_id}/wealth-inbox/eu"
}

import {
  to = cloudflare_queue.jobs
  id = "${var.account_id}/fd53aef876c54a538faa7f8888151955"
}

import {
  to = cloudflare_queue.dead
  id = "${var.account_id}/4c68ad8e21dc490e98db20a89deb82c0"
}
