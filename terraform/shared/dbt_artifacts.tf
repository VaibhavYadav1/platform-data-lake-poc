# E3: GCS bucket for per-run dbt artifacts (run_results.json, manifest.json).
# Written by poc-dbt-runner-<env> (dbt/entrypoint.sh) under <env>/<run_id>/.
# sa-dwh-writer-<env> gets objectAdmin per environment in terraform/env/dbt_runner.tf.

resource "google_storage_bucket" "dbt_artifacts" {
  project  = var.project_id
  name     = "${var.project_id}-dbt-artifacts"
  location = var.region

  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = true

  lifecycle_rule {
    condition {
      age = 30
    }
    action {
      type = "Delete"
    }
  }

  labels = {
    poc        = "phase2"
    managed_by = "terraform"
    task       = "e3"
  }
}
