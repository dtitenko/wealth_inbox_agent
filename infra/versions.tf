terraform {
  required_version = "~> 1.13"

  required_providers {
    cloudflare = {
      source  = "cloudflare/cloudflare"
      version = "~> 5.29"
    }
    grafana = {
      source  = "grafana/grafana"
      version = "~> 5.3"
    }
  }

  # The bucket is shared with another project in the same account; the key must stay unique to this one.
  # Endpoint and credentials come from scripts/tofu.sh.
  backend "s3" {
    bucket = "dimaruns-tofu-state"
    key    = "wealth-inbox/terraform.tfstate"
    region = "auto"

    # R2 is not AWS: skip AWS-only checks.
    skip_credentials_validation = true
    skip_region_validation      = true
    skip_requesting_account_id  = true
    skip_metadata_api_check     = true
    skip_s3_checksum            = true
    use_path_style              = true

    use_lockfile = true
  }
}

# Authenticates with CLOUDFLARE_API_TOKEN.
provider "cloudflare" {}

# Authenticates with GRAFANA_URL and GRAFANA_AUTH.
provider "grafana" {}
