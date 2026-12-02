# E1: checks on pull requests to main, and only on pull requests. Both run as sa-cloudbuild (read-only).
#   poc-pr-terraform-plan  cloudbuild/pr-terraform-plan.yaml  plan shared/dev/int, post the plan as a PR comment
#   poc-pr-checks          cloudbuild/pr.yaml                 pytest, rule checks, dbt CI
# There is deliberately no push trigger here. Pushes to main are handled by the poc-deploy-* and
# poc-infra-apply triggers in cloudbuild_main.tf (E2). Plan: docs/poc2/cicd-monorepo-plan.md, section 14.
#
# One-time, by hand: install the Cloud Build GitHub app on the repository (see the runbook).
# A trigger's name is the check name GitHub shows, so it is the one to mark as required in branch protection.
#
# The repository is public. COMMENTS_ENABLED_FOR_EXTERNAL_CONTRIBUTORS_ONLY: a pull request from someone without write
# access builds only after a collaborator comments /gcbrun. Read such a PR's changes (cloudbuild/, scripts/) first:
# the build can read secrets and the GitHub token.

variable "github_owner" {
  description = "GitHub user or organisation that owns the repository."
  type        = string
  default     = "VaibhavYadav1"
}

variable "github_repo" {
  description = "GitHub repository name."
  type        = string
  default     = "platform-data-lake-poc"
}

variable "cloudbuild_main_trigger_disabled" {
  description = "Disable the push-to-main deploy triggers (poc-deploy-* and poc-infra-apply, cloudbuild_main.tf). False: a push or merge to main deploys what it touches."
  type        = bool
  default     = true
}

variable "cloudbuild_triggers_disabled" {
  description = "Disable the pull request check trigger (poc-pr-checks). Deploy triggers have their own switch, cloudbuild_main_trigger_disabled."
  type        = bool
  default     = true
}

variable "cloudbuild_pr_plan_disabled" {
  description = "Disable poc-pr-terraform-plan (Terraform plan as a comment on every pull request). Turn on only after the token is in secret github-pr-comment-token: without a version every build fails at the start."
  type        = bool
  default     = true
}

# GitHub token the PR plan build uses to comment. Terraform creates the empty secret only; the value is added by hand
# (docs/poc2/cicd-monorepo-plan.md, section 14), so it never appears in code or state.
# sa-cloudbuild already reads every secret's value (roles/secretmanager.secretAccessor, cloudbuild_sa.tf).
resource "google_secret_manager_secret" "github_pr_comment_token" {
  project   = var.project_id
  secret_id = "github-pr-comment-token"
  labels    = { poc = "phase2", managed_by = "terraform", task = "e1" }

  replication {
    auto {}
  }
}

resource "google_cloudbuild_trigger" "pr_terraform_plan" {
  disabled = var.cloudbuild_pr_plan_disabled

  project     = var.project_id
  name        = "poc-pr-terraform-plan"
  description = "E1: terraform fmt and plan (shared, dev, int) on every pull request to main, posted as a PR comment"
  filename    = "cloudbuild/pr-terraform-plan.yaml"
  # No included_files: a required check must report on every PR, or GitHub waits for it forever.

  service_account = google_service_account.cloudbuild.id
  depends_on      = [google_project_iam_member.cloudbuild, google_secret_manager_secret.github_pr_comment_token]

  github {
    owner = var.github_owner
    name  = var.github_repo

    pull_request {
      branch          = "^main$"
      comment_control = "COMMENTS_ENABLED_FOR_EXTERNAL_CONTRIBUTORS_ONLY"
    }
  }

  # _PR_NUMBER is filled in by Cloud Build for pull request triggers.
}

resource "google_cloudbuild_trigger" "pr_checks" {
  disabled = var.cloudbuild_triggers_disabled

  project     = var.project_id
  name        = "poc-pr-checks"
  description = "E1: pytest, rule checks and dbt CI on every pull request to main (Terraform: poc-pr-terraform-plan)"
  filename    = "cloudbuild/pr.yaml"

  service_account = google_service_account.cloudbuild.id
  depends_on      = [google_project_iam_member.cloudbuild]

  github {
    owner = var.github_owner
    name  = var.github_repo

    pull_request {
      branch          = "^main$"
      comment_control = "COMMENTS_ENABLED_FOR_EXTERNAL_CONTRIBUTORS_ONLY"
    }
  }

  # _PR_NUMBER is filled in by Cloud Build for pull request triggers.
}
