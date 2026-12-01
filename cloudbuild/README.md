# cloudbuild

**Owner:** Dev 4  
**Tasks:** E1, E2. Per-service deploy design: [docs/poc2/cicd-monorepo-plan.md](../docs/poc2/cicd-monorepo-plan.md)

A push to `main` starts only the triggers whose files it touches (`included_files`, set in
`terraform/shared/cloudbuild_main.tf`). A merged pull request is a push to `main` too.

| File | Trigger | Starts on changes to | Does |
| --- | --- | --- | --- |
| `pr-terraform-plan.yaml` | `poc-pr-terraform-plan` | every pull request to `main` | `terraform fmt`, plan shared/dev/int, plan posted as a PR comment. Never applies (section 14 of the plan) |
| `pr.yaml` | `poc-pr-checks` | every pull request to `main` | pytest, rule checks, dbt CI. Never applies |
| `deploy-simulator.yaml` | `poc-deploy-simulator` | `simulator/**`, `sql/g2/**` | test, build, push, `gcloud run jobs update poc-source-simulator`, one smoke tick |
| `deploy-crm-loader.yaml` | `poc-deploy-crm-loader` | `loaders/crm/**` | test, build, push, `gcloud run jobs update poc-crm-loader` |
| `deploy-dbt-runner.yaml` | `poc-deploy-dbt-runner` | `dbt/**`, `orchestration/publish/**` | build, push, update `poc-dbt-runner-{dev,int}`, publish dbt docs |
| `infra.yaml` | `poc-infra-apply` | `terraform/**`, `orchestration/*.workflow.yaml` | `terraform apply` shared, dev, int |

Each trigger also starts on changes to its own YAML file.

**Images:** tagged with the full commit SHA plus `latest`. Terraform sets a job's image only when it creates the
job (`:latest`) and ignores it afterwards, so the deploy pipelines are the only thing that changes it.

**Switches** in `terraform/shared/terraform.tfvars`: `cloudbuild_main_trigger_disabled` (the four push triggers), `cloudbuild_pr_plan_disabled` (`poc-pr-terraform-plan`) and `cloudbuild_triggers_disabled` (`poc-pr-checks`). `true` = off.

**Rollback:** `gcloud run jobs update <job> --region us-central1 --image <repo>/<image>:<previous sha>`.
