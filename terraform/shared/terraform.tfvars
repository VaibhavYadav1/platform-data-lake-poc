project_id  = "gks-datalake-poc2-dev"
region      = "us-central1"
alert_email = "d58496961@gmail.com"

# A8: simulator image
simulator_image = "us-central1-docker.pkg.dev/gks-datalake-poc2-dev/poc/poc-source-simulator:b2ec315"

# B2: the simulator writes the hourly CRM export here (bucket created in crm_exports.tf)
simulator_crm_bucket = "gks-datalake-poc2-dev-crm-exports"

# E1, E2: Cloud Build triggers enabled
cloudbuild_triggers_disabled = true # poc-pr-checks stays off

# poc-main-deploy ON: every merge to main builds the images and applies shared, dev and int
cloudbuild_main_trigger_disabled = false

# D2: these three were created by hand before the service_accounts module existed. Terraform must not try to
# create them again (409 already exists); their role grants are still managed by the module.
skip_service_accounts = ["sa-simulator", "sa-crm-loader", "sa-orchestrator"]

# D5, D6: who runs the security suite. Token creator on the test identities only (never on a writer).
security_test_runners = ["user:patilshreyash2112@gmail.com"]
