project_id  = "gks-datalake-poc2-dev"
region      = "us-central1"
alert_email = "d58496961@gmail.com"

# B2: the simulator writes the hourly CRM export here (bucket created in crm_exports.tf)
simulator_crm_bucket = "gks-datalake-poc2-dev-crm-exports"

# Cloud Build triggers. true = off. Image tags are never set here: the deploy pipelines set them and Terraform
# ignores them (docs/poc2/cicd-monorepo-plan.md).
cloudbuild_triggers_disabled = true # poc-pr-checks stays off (pushes go straight to main)

# Push-to-main deploys: poc-deploy-simulator, -crm-loader, -dbt-runner and poc-infra-apply (they replace
# poc-main-deploy). ON HOLD until step 5 of the plan: flip to false after the first apply and hand-run deploys pass.
cloudbuild_main_trigger_disabled = true

# D2: these three were created by hand before the service_accounts module existed. Terraform must not try to
# create them again (409 already exists); their role grants are still managed by the module.
skip_service_accounts = ["sa-simulator", "sa-crm-loader", "sa-orchestrator"]

# D5, D6: who runs the security suite. Token creator on the test identities only (never on a writer).
security_test_runners = ["user:patilshreyash2112@gmail.com"]
