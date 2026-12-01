# E2: deploy on push to main. Image repository, the account CD runs as, and the deploy triggers.
#
# The deploy account can change infrastructure, unlike sa-cloudbuild (plan only). Anything that
# lands on main runs as it. Sandbox project only (D-22).

resource "google_artifact_registry_repository" "poc" {
  project       = var.project_id
  location      = var.region
  repository_id = "poc"
  format        = "DOCKER"
  description   = "dbt runner and CRM loader images, tagged with the commit SHA"

  labels = {
    poc = "phase2"
  }
}

resource "google_service_account" "cloudbuild_deploy" {
  project      = var.project_id
  account_id   = "sa-cloudbuild-deploy"
  display_name = "Cloud Build CD (terraform apply, image push)"
}

resource "google_project_iam_member" "cloudbuild_deploy" {
  for_each = toset([
    "roles/logging.logWriter",
    "roles/editor",                          # create and change the sandbox's resources
    "roles/resourcemanager.projectIamAdmin", # grant roles to the service accounts it creates
    "roles/iam.serviceAccountAdmin",         # create service accounts
    "roles/iam.serviceAccountUser",          # attach them to Cloud Run jobs and workflows
    "roles/artifactregistry.writer",         # push images
    # editor cannot read secret values or get/set IAM policies on single resources; Terraform does both
    # (build failures of 2026-11-26, docs/poc2/cicd-monorepo-plan.md bug B1). One role per IAM member type in the code.
    "roles/secretmanager.admin",       # secret IAM members, and datastream_pg reads the poc-ops-db-datastream secret value
    "roles/pubsub.admin",              # IAM members on the case-events topic, DLQ and subscription
    "roles/run.admin",                 # Cloud Run job IAM members; gcloud run jobs update in cloudbuild/deploy-*.yaml
    "roles/storage.admin",             # bucket IAM members (CRM exports, dbt docs, tfstate)
    "roles/bigquery.admin",            # dataset IAM members, data policies and their IAM (POC D)
    "roles/datacatalog.categoryAdmin", # policy tag IAM members (POC D)
  ])

  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.cloudbuild_deploy.email}"
}

resource "google_storage_bucket_iam_member" "cloudbuild_deploy_state" {
  bucket = var.tfstate_bucket
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.cloudbuild_deploy.email}"
}

# One trigger per deployable unit (replaces the single poc-main-deploy, docs/poc2/cicd-monorepo-plan.md).
# A push to main starts every trigger whose included_files it touches, and no others. A merged pull request is a
# push to main too, so this covers merges and direct commits alike.
#
# Service triggers build, push and deploy their image with `gcloud run jobs update`; they never run Terraform.
# Only poc-infra-apply runs Terraform, and Terraform ignores job images (lifecycle ignore_changes on each job).
#
# Keep each list in step with what the build reads: a Dockerfile COPY or a Terraform file() outside the folder
# must be listed, or a change to it will not deploy. Each pipeline's own YAML is listed so editing it redeploys.
locals {
  deploy_triggers = {
    "poc-deploy-simulator" = {
      config      = "cloudbuild/deploy-simulator.yaml"
      description = "Test, build and deploy poc-source-simulator on pushes touching simulator/"
      files       = ["simulator/**", "sql/g2/**", "cloudbuild/deploy-simulator.yaml"] # sql/g2: schema the simulator tests apply
    }
    "poc-deploy-crm-loader" = {
      config      = "cloudbuild/deploy-crm-loader.yaml"
      description = "Test, build and deploy poc-crm-loader on pushes touching loaders/crm/"
      files       = ["loaders/crm/**", "cloudbuild/deploy-crm-loader.yaml"]
    }
    "poc-deploy-dbt-runner" = {
      config      = "cloudbuild/deploy-dbt-runner.yaml"
      description = "Build and deploy poc-dbt-runner-{env} and publish dbt docs on pushes touching dbt/ or orchestration/publish/"
      files       = ["dbt/**", "orchestration/publish/**", "cloudbuild/deploy-dbt-runner.yaml"] # the image copies orchestration/publish
    }
    "poc-infra-apply" = {
      config      = "cloudbuild/infra.yaml"
      description = "terraform apply shared, dev, int on pushes touching Terraform or the workflow YAMLs it reads"
      files       = ["terraform/**", "orchestration/*.workflow.yaml", "cloudbuild/infra.yaml"] # workflow YAMLs are read with file()
    }
  }
}

resource "google_cloudbuild_trigger" "deploy" {
  for_each = local.deploy_triggers

  disabled       = var.cloudbuild_main_trigger_disabled
  project        = var.project_id
  name           = each.key
  description    = each.value.description
  filename       = each.value.config
  included_files = each.value.files

  service_account = google_service_account.cloudbuild_deploy.id
  depends_on      = [google_project_iam_member.cloudbuild_deploy]

  github {
    owner = var.github_owner
    name  = var.github_repo

    push {
      branch = "^main$"
    }
  }
}
