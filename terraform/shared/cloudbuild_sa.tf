# Service account the PR trigger runs as. New projects have no default Cloud Build account,
# so the trigger must name one. CI only plans: read access to the project, never write access
# to infrastructure. The dbt CI build writes only to the dbt_pr_* datasets it creates.

variable "tfstate_bucket" {
  description = "Terraform state bucket. Created by hand once (see the runbook)."
  type        = string
  default     = "gks-datalake-poc2-dev-tfstate"
}

resource "google_service_account" "cloudbuild" {
  project      = var.project_id
  account_id   = "sa-cloudbuild"
  display_name = "Cloud Build (CI and CD)"
}

resource "google_project_iam_member" "cloudbuild" {
  for_each = toset([
    "roles/logging.logWriter",    # build logs (pr.yaml uses CLOUD_LOGGING_ONLY)
    "roles/viewer",               # terraform plan refreshes state by reading resources
    "roles/bigquery.dataEditor",  # dbt build into dbt_pr_* datasets; bq mk creates them
    "roles/bigquery.jobUser",     # run BigQuery jobs
    "roles/iam.securityReviewer", # plan reads IAM policies
    "roles/secretmanager.viewer", # plan reads secret metadata (not values; values: below, per secret)
  ])

  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.cloudbuild.email}"
}

# Secret VALUES this account may read: only the ones a PR build needs, granted per secret, not project-wide.
# A PR build runs the PR's own pipeline file, so whatever this account can read, a malicious PR could too (the
# /gcbrun gate on fork PRs is the main protection, docs/poc2/cicd-monorepo-plan.md 14.2). A secret added later is
# NOT readable by PR builds unless it is added here on purpose.
#   poc-ops-db-postgres/-datastream/-simulator: the plan refreshes google_secret_manager_secret_version.db (reads the
#     value), and datastream_pg reads poc-ops-db-datastream with a data source. NB: these passwords are also in the
#     Terraform state (random_password), which this account reads; narrowing here doesn't hide them from it.
#   github-pr-comment-token: the PR plan comment (cloudbuild/pr-terraform-plan.yaml).
resource "google_secret_manager_secret_iam_member" "cloudbuild_reads" {
  for_each = merge(
    { for k, id in module.cloudsql_g2.secret_ids : "db-${k}" => id },
    { github-pr-comment-token = google_secret_manager_secret.github_pr_comment_token.secret_id },
  )

  project   = var.project_id
  secret_id = each.value
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.cloudbuild.email}"
}

# State bucket, read-only: a plan with -lock=false only reads state (init lists, plan gets). objectViewer, not
# objectUser: a PR build runs the PR's own pipeline file and must not be able to overwrite or delete the state.
resource "google_storage_bucket_iam_member" "cloudbuild_state" {
  bucket = var.tfstate_bucket
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${google_service_account.cloudbuild.email}"
}
