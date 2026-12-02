# E3: the Cloud Run job that runs dbt and publish.py, once per environment. The workflows start it with container
# arguments (orchestration/micro_batch.workflow.yaml, full_load.workflow.yaml); the commands are in dbt/entrypoint.sh.
#
# The image is built from dbt/Dockerfile by cloudbuild/deploy-dbt-runner.yaml on pushes touching dbt/ or
# orchestration/publish/, tagged with the commit SHA, and deployed with `gcloud run jobs update --image`.
# Terraform sets the image only when the job is created; after that it ignores it (lifecycle below).
# The job runs as sa-dwh-writer-<env> (terraform/env/security.tf).

variable "image_tag" {
  description = "Image tag used only when the dbt-runner job is first created. After that cloudbuild/deploy-dbt-runner.yaml sets the image and Terraform ignores it. Do not set this in tfvars."
  type        = string
  default     = "latest"
}

resource "google_cloud_run_v2_job" "dbt_runner" {
  project             = var.project_id
  name                = "poc-dbt-runner-${var.env}"
  location            = var.region
  deletion_protection = false
  labels              = { poc = "phase2", env = var.env, managed_by = "terraform", task = "e3" }

  template {
    task_count = 1
    template {
      service_account = "sa-dwh-writer-${var.env}@${var.project_id}.iam.gserviceaccount.com"
      timeout         = "900s" # the workflow waits 1200s (dbt_timeout_seconds)
      max_retries     = 0      # the workflow decides what a failure means

      containers {
        image = "${var.region}-docker.pkg.dev/${var.project_id}/poc/dbt-runner:${var.image_tag}"

        resources {
          limits = { cpu = "2000m", memory = "2Gi" } # the API reports millicores; "2" showed a diff on every plan (B19)
        }

        dynamic "env" {
          for_each = {
            DBT_TARGET  = var.env
            GCP_PROJECT = var.project_id
            POC_PROJECT = var.project_id
          }
          content {
            name  = env.key
            value = env.value
          }
        }
      }
    }
  }

  lifecycle {
    precondition {
      condition     = var.image_tag != ""
      error_message = "image_tag cannot be empty. Set via -var image_tag=<sha> or use default 'latest'."
    }
    # The image is deployed by cloudbuild/deploy-dbt-runner.yaml (gcloud run jobs update), not by Terraform.
    ignore_changes = [
      template[0].template[0].containers[0].image,
      template[0].template[0].containers[0].name, # set by Cloud Run/gcloud (e.g. "crm-loader-1"); not ours (B19)
      client,
      client_version,
    ]
  }
}

# E3: allow sa-dwh-writer-<env> to archive run_results.json and manifest.json after each run.
resource "google_storage_bucket_iam_member" "dbt_artifacts_writer" {
  bucket = "${var.project_id}-dbt-artifacts"
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:sa-dwh-writer-${var.env}@${var.project_id}.iam.gserviceaccount.com"
}

