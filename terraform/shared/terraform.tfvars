project_id  = "gks-datalake-poc2-dev"
region      = "us-central1"
alert_email = "d58496961@gmail.com"

# B2: the simulator writes the hourly CRM export here (bucket created in crm_exports.tf)
simulator_crm_bucket = "gks-datalake-poc2-dev-crm-exports"

# A7: the tick publishes 1-5 case events per tick here (topic from case_events.tf). Empty = case events off.
simulator_case_topic = "projects/gks-datalake-poc2-dev/topics/poc-case-events"

# Cloud Build triggers. true = off. Image tags are never set here: the deploy pipelines set them and Terraform
# ignores them (docs/poc2/cicd-monorepo-plan.md).
cloudbuild_triggers_disabled = false # poc-pr-checks (pytest, rule checks, dbt CI), ON (E1)

# poc-pr-terraform-plan: plan as a PR comment, ON. Until the GitHub token is in secret github-pr-comment-token it
# still plans and gates, and prints the comment in the build log instead of posting it (section 14).
cloudbuild_pr_plan_disabled = false

# Push-to-main deploys: poc-deploy-simulator, -crm-loader, -dbt-runner and poc-infra-apply (they replace
# poc-main-deploy), ON. Created enabled by the first apply of this file; creating a trigger starts no build.
# Emergency stop: true, then apply shared.
cloudbuild_main_trigger_disabled = false

# D2: these three were created by hand before the service_accounts module existed. Terraform must not try to
# create them again (409 already exists); their role grants are still managed by the module.
skip_service_accounts = ["sa-simulator", "sa-crm-loader", "sa-orchestrator"]

# D9: the dbt writers must read tagged personal-data columns in full (they tokenise them), or tagging raw_g2 /
# raw_crm breaks every dbt build. Only dev's writer exists; add "int" once E9 creates sa-dwh-writer-int.
writers_exist = true
writer_envs   = ["dev"]

# D5 case 5: sa-pii-probe reads raw_crm (and sa-crm-loader writes it), so the probe is stopped by the policy tag
# on the contact columns and not by dataset access.
crm_landing_dataset = "raw_crm"

# D5, D6: who runs the security suite. Token creator on the test identities only (never on a writer).
security_test_runners = ["user:patilshreyash2112@gmail.com"]

# D10, F5: Looker Studio viewers as one Google Group (job user here; viewer on wh_<env> in <env>.tfvars).
# Members get in through the group; g2.store_access decides each member's tenant. The group must exist before apply.
human_readers = ["group:gks-poc-looker-viewers@googlegroups.com"]
