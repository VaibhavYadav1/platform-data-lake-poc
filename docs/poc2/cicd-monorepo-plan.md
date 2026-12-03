# CI/CD for the monorepo: per-service deploy triggers

| | |
| --- | --- |
| **Status** | Implemented on branch `feat/cicd-per-service-deploy`, triggers switched on in code, **not merged, not applied**. Decisions: section 11. Log: section 12. Merge and deploy runbook: section 13. PR plan comments: section 14. |
| **Replaces** | The single `poc-main-deploy` trigger and `cloudbuild/main.yaml` (E2). |
| **Audience** | A developer or an AI agent implementing it step by step. Every step has a "done when". |
| **Scope** | Sandbox project only (D-22). Moving from direct pushes to `main` to pull requests with a Terraform plan comment (section 14). |

---

## 0. Summary

**Goal:** a push to `main` rebuilds and redeploys only the services whose code changed, and infrastructure changes are applied separately.

**Design in one picture:**

```
push to main
   │
   ├─ simulator/**                       ──► poc-deploy-simulator  ──► test → build → push → gcloud run jobs update poc-source-simulator
   ├─ loaders/crm/**                     ──► poc-deploy-crm-loader ──► test → build → push → gcloud run jobs update poc-crm-loader
   ├─ dbt/**, orchestration/publish/**   ──► poc-deploy-dbt-runner ──► build → push → update poc-dbt-runner-{dev,int} → dbt docs
   └─ terraform/**, orchestration/*.workflow.yaml ──► poc-infra-apply ──► terraform apply shared → dev → int
```

**The key rule:** Terraform owns *what a job is* (service account, env vars, secrets, volumes, schedule). The service pipelines own *which image version it runs*. Terraform is told to ignore the `image` field (`lifecycle { ignore_changes }`), so the two never overwrite each other.

---

## 1. Why this design (and why not the simpler versions)

### 1.1 What the earlier analysis got right
- Building an image and deploying it are separate operations.
- One pipeline that rebuilds everything on every push is wasteful in a monorepo. Per-service triggers with an **included files** filter are the standard fix: Cloud Build starts a trigger only when the push changes a file that matches its filter.
- Concurrent `terraform apply` runs against the same state are a real risk.

### 1.2 Why "each service trigger runs `terraform apply` with `TF_VAR_image_tag`" breaks in this repo

1. **One tag variable is shared by several services.** In `terraform/shared`, `var.image_tag` ([crm_exports.tf:14](../../terraform/shared/crm_exports.tf#L14)) sets the crm-loader image. In `terraform/env`, a variable with the same name ([dbt_runner.tf:7](../../terraform/env/dbt_runner.tf#L7)) sets the dbt-runner image. Suppose a simulator-only push runs `apply-shared` with `TF_VAR_image_tag=<sha>`. Terraform would also point `poc-crm-loader` at `crm-loader:<sha>`, but that image was never built because crm-loader didn't change. **The job breaks on its next run.**
2. **One state file per directory.** Every service in `terraform/shared` (simulator, crm-loader, case events, Datastream, monitoring…) shares the state at `gs://gks-datalake-poc2-dev-tfstate/shared`. With per-service triggers all running `apply-shared`, a push touching two services starts two applies that queue on the lock. Each one also re-applies *all* of shared, including drift from changes made by hand.
3. **A per-service tag variable alone doesn't fix (1).** For services that didn't change, Terraform still needs "the tag currently deployed". Nothing stores that value, because the tag lives only in the build's memory, in state and in the job itself (see section 2.4). You would have to read it back from the live job on every run.
4. **`-var-file` beats `TF_VAR_`.** If anyone ever pins a tag in a `.tfvars` file, it silently wins over the pipeline's value, because `-var-file` on the command line has the highest precedence. This is exactly how the simulator got stuck (bug B2).

### 1.3 Option chosen: Terraform ignores the image, pipelines deploy it

| Concern | How it's handled |
| --- | --- |
| Only changed services rebuild | `included_files` per trigger |
| Unchanged services keep their image | Their pipeline doesn't run, and Terraform ignores `image` |
| State lock contention | Service pipelines never touch Terraform state. Only `poc-infra-apply` does, and it already uses `-lock-timeout=300s` |
| Image tag pinned in tfvars | No longer possible to cause harm: Terraform ignores `image` after creation |
| Traceability | Image tag = full commit SHA, plus an OCI `revision` label in the image |

**Trade-off you accept:** Terraform state no longer tells you which image is running. Use `gcloud run jobs describe` (section 8). For a sandbox POC this is the usual, accepted pattern.

**Rejected alternative (one trigger with a "what changed" script):** it needs `git diff` inside the build. GitHub-triggered Cloud Build sources come without full history, so you must clone or fetch again. More script, same result as `included_files`.

---

## 2. Current state (verified 2026-11-30)

### 2.1 Services that ship as container images

| Service | Code | Dockerfile / build context | Cloud Run job | Terraform | Image set by | Live image |
| --- | --- | --- | --- | --- | --- | --- |
| Source simulator | `simulator/` | `simulator/Dockerfile`, context `simulator/` | `poc-source-simulator` | [shared/simulator.tf:79](../../terraform/shared/simulator.tf#L79) | `var.simulator_image`, **pinned in tfvars** | `poc-source-simulator:b2ec315` (2026-11-25) |
| CRM loader | `loaders/crm/` | `loaders/crm/Dockerfile`, context `loaders/crm/` | `poc-crm-loader` | [shared/crm_exports.tf:67](../../terraform/shared/crm_exports.tf#L67) | `var.image_tag` (default `latest`) | `crm-loader@sha256:6f64…` (digest, set outside Terraform) |
| dbt runner | `dbt/` + `orchestration/publish/` | `dbt/Dockerfile`, context **repo root** | `poc-dbt-runner-dev` (`-int` later) | [env/dbt_runner.tf:13](../../terraform/env/dbt_runner.tf#L13) | `var.image_tag` (default `latest`) | `dbt-runner@sha256:6c9e…` (digest, set outside Terraform) |

Other live jobs: `hello-job` isn't in Terraform. It's probably left over from a test (see C4).

Schedulers that run these images: `poc-simulator-tick` (**ENABLED**, every 5 min), `poc-micro-batch-dev` (ENABLED, every 15 min; it also starts the CRM loader). `poc-crm-loader-hourly` (PAUSED) is removed from Terraform and is deleted by the next apply; the micro-batch is the only loader trigger (docs/poc2/POC-B-pending-changes.md, H-a).

### 2.2 Cloud Build triggers

| Trigger | Fires on | Config | Runs as | State |
| --- | --- | --- | --- | --- |
| `poc-pr-checks` | PR to `main` | `cloudbuild/pr.yaml` | `sa-cloudbuild` (plan only) | **disabled** |
| `poc-main-deploy` | push to `main` | `cloudbuild/main.yaml` | `sa-cloudbuild-deploy` | **disabled** |

Both triggers are disabled by `cloudbuild_triggers_disabled = true` in [terraform.tfvars:12](../../terraform/shared/terraform.tfvars#L12), set in commit `1272dbd` ("Dissable cloud build trigger", 2026-11-26) after the deploy runs kept failing.

### 2.3 Recent `poc-main-deploy` runs: all failed at `apply-shared`

Builds `2e0d2dd5`, `92f17a70`, `cdd2072e` and others (2026-11-26). The image steps succeeded; Terraform failed with:

```
Error: error retrieving available secret manager secret version access: googleapi: Error 403:
       Permission 'secretmanager.versions.access' denied ...
Error: ... pubsub topic "poc-case-events-dlq" with IAM Member ... Error 403: User not authorized
Error: ... pubsub subscription "poc-case-events-to-bq" with IAM Member ... Error 403: User not authorized
```

This is bug B1 below. **Even if you re-enable the old trigger, it can't deploy anything.**

### 2.4 Where an image tag lives (so nobody looks for it in Git)

```
GitHub push → Cloud Build build metadata (substitutions.COMMIT_SHA)
           → $COMMIT_SHA is swapped into the YAML before each step runs
           → the step's container gets it as an env var (memory only, gone when the step ends)
After deploy it is recorded in:  Artifact Registry tag  |  the Cloud Run job spec  |  (old design only) Terraform state
```

---

## 3. Bugs and issues found

Severity: **High** = blocks CI/CD or deploys wrong code. **Med** = causes wrong or confusing results. **Low** = cleanup.

| ID | Sev | Issue | Evidence | Fixed in step |
| --- | --- | --- | --- | --- |
| B1 | High | `sa-cloudbuild-deploy` lacks permissions. `roles/editor` can't read secret *values* or read/set resource IAM policies, and Terraform does both. | Build logs above. Data source [datastream_pg/main.tf:9](../../terraform/modules/datastream_pg/main.tf#L9) reads secret `poc-ops-db-datastream`; Pub/Sub topic and subscription IAM members in `pubsub_bq` | Step 1 |
| B2 | High | The simulator image is pinned in tfvars (`simulator_image = ...:b2ec315`), so no pipeline can ever change it. Live job is 5 simulator commits behind (`bff3705` A7 case events, `edf7171` A9 wheel writer, `5bab1d8` POC D store access, …). | [terraform.tfvars:6](../../terraform/shared/terraform.tfvars#L6), [simulator.tf:93](../../terraform/shared/simulator.tf#L93) | Steps 2, 6 |
| B3 | High | One shared `image_tag` variable drives several services (see 1.2). Any per-service apply would point other jobs at tags that don't exist. | [crm_exports.tf:14](../../terraform/shared/crm_exports.tf#L14), [dbt_runner.tf:7](../../terraform/env/dbt_runner.tf#L7) | Step 2 |
| B4 | High | Both triggers are disabled, so nothing builds on push. | tfvars line 12; `gcloud builds triggers list` | Step 5 |
| B5 | Med | Drift: crm-loader and dbt-runner jobs run images pinned by **digest**, set by hand, while Terraform config says `:latest`. The next apply would silently switch them to whatever `:latest` is. | `gcloud run jobs list` | Step 2 (`ignore_changes`) |
| B6 | Med | `poc-simulator-tick` is ENABLED and runs old code `b2ec315` every 5 minutes. Data generated now has no A9 wheel or wheel_event writes. Don't judge the simulator's output until the new image is live. | `gcloud scheduler jobs list` | Step 6 |
| B7 | Med | `pr.yaml` only runs on pull requests, and this repo pushes straight to `main`, so **no checks run at all**. `pr.yaml`'s pytest also skips `simulator/`. | [cloudbuild_triggers.tf:28](../../terraform/shared/cloudbuild_triggers.tf#L28), [pr.yaml](../../cloudbuild/pr.yaml) | Step 3 (tests in each service pipeline). Optional C1 |
| B8 | Med | CRLF line endings. `core.autocrlf=true` and no `.gitattributes`. Heredocs in `.tf` files (for example monitoring `documentation.content`) get `\r\n` on Windows and `\n` in Cloud Build, so every apply from the other side shows a false diff. Workflow YAMLs already work around this with `replace(file(...), "\r\n", "\n")`. | Diff noise in build `2e0d2dd5` (`-`/`+` lines identical) | Step 2.5 |
| B9 | Low | `main.yaml` builds the simulator without `--build-arg GIT_SHA` and without a `:latest` tag. `simulator/Dockerfile` has no `revision` label. | [main.yaml:61-67](../../cloudbuild/main.yaml#L61-L67) | Step 3 |
| B10 | Low | `main.yaml` comment "TF_VAR_image_tag ignored until a module declares it" is stale. Comment on tfvars line 11 says "triggers enabled" but the value disables them. | | Steps 2, 4 |
| B11 | Low | `terraform/modules/run_jobs/` isn't used by any root module. It duplicates `dbt_runner.tf` and the crm-loader job, so it's easy to edit the wrong file. | `grep 'source = "../modules/run_jobs"'` finds nothing | C3 (optional) |
| B12 | Low | The Datastream data source puts the DB password in plaintext in Terraform state (`data "google_secret_manager_secret_version"`). Not a CI/CD bug, but the state bucket must stay tightly restricted. | [datastream_pg/main.tf:9](../../terraform/modules/datastream_pg/main.tf#L9) | Note only |

Found while implementing (2026-11-30):

| ID | Sev | Issue | Evidence | Fix |
| --- | --- | --- | --- | --- |
| B13 | High | **The simulator image would crash on start at `main` HEAD.** `simulator/cli.py` imported `seed` and `state` at the top of the module (commit `69d5e07`, 2026-11-26), and both pull in `data_lake_schema`, which the image doesn't install. Every tick would fail with `ModuleNotFoundError`. The live image `b2ec315` predates this, which is why nobody noticed. | `test_tick_does_not_need_data_lake_schema` fails. Reproduced in `python:3.12-slim` | Both top-level imports removed. The lazy imports inside the commands that use them were already there |
| B14 | High | `google-cloud-bigquery` was missing from `simulator/requirements-runtime.txt` ("add with A9" was never done). Once the job gets `G2DL_PROJECT`, the tick raises "wheel_writer dependencies are missing". | [requirements-runtime.txt](../../simulator/requirements-runtime.txt) | Added `google-cloud-bigquery>=3.25,<4` |
| B15 | High | A9's Terraform was never applied. The `sim_g2_datalake` dataset was created by hand (not in state, so the plan would fail with 409), and the live job has no `G2DL_PROJECT`/`G2DL_DATASET` env vars and no write grant on the dataset. Even with new code, no wheel events would be written. | Plan: dataset "will be created", job env "+ G2DL_*" | `import` block in [simulator.tf](../../terraform/shared/simulator.tf). The apply adds the env vars and grant |
| B16 | Med | The simulator tests can't install `requirements-dev.txt` in Cloud Build: it pulls `data-lake-schema` from the Phase 1 project's private registry. | [simulator/requirements.txt](../../simulator/requirements.txt) | The pipeline installs `requirements-runtime.txt` + pytest (what the image ships) and skips `test_baseline.py`/`test_scripted.py` (seed only) |
| B17 | Med | `--plant-issues` planted the unknown customer type (DQ36) only 30% of the time, so most acceptance runs planted nothing, and `test_plant_issues_adds_unknown_type` always failed (seed 42 misses). POC B requires the simulator to be *able to* plant one. | `simulator/crm_export.py` `plant_issues` | **Fixed:** always planted when asked. Test passes; no deselect in CI |
| B18 | Med | CRM export files were written in text mode, so on Windows `
` became `
` and the files no longer matched the size and MD5 in `manifest.json`. The CRM loader checks both, so **an export written on Windows was rejected**. Linux (the cloud tick) was not affected. `test_manifest_has_correct_metadata` failed on Windows only. | `write_export_folder` in `simulator/crm_export.py` | **Fixed:** files written as bytes |
| B19 | Low | `cpu = "1"` in config vs `"1000m"` from the API, and the container `name` set by Cloud Run/gcloud, showed as an in-place diff on every job: noise in every PR comment and a pointless update on every auto-apply. | Plans of shared and dev | **Fixed:** `"1000m"`/`"2000m"` in the job resources, container `name` in `ignore_changes`. The crm-loader job no longer appears in the plan |

---

## 4. Rules for whoever implements this (human or agent)

1. Work only in `datalake-POC-phase2/platform-data-lake-poc`. The Phase 1 repos are read-only.
2. Commit straight to `main`. If a push is rejected, stop and ask.
3. **Never run `terraform apply` without showing the plan to the human first.** Stop if the plan *destroys* or *replaces* anything you didn't expect, especially `google_cloud_run_v2_job`, `google_sql_database_instance`, `google_datastream_*`, `google_bigquery_dataset`.
4. Only the human enables the triggers (step 5).
5. Order matters: step 1 → 2 → 3 → 4 are applied **by hand** in one sitting, *before* any trigger is enabled.
6. Record what was done in the POC A guide (section 17.0 log, 5.1 status, section 21) for the simulator parts.

---

## 5. Implementation steps

### Step 1: Fix the deploy service account's permissions (B1)

**Why:** CD runs `terraform apply` as `sa-cloudbuild-deploy`. `roles/editor` creates and changes most resources, but by design it can't *read secret values* or *get/set IAM policies on individual resources*. This repo has many resource-level IAM bindings (Pub/Sub, buckets, secrets, Cloud Run job invokers, BigQuery datasets, policy tags). The account can't grant itself these roles, so a human applies this step.

**1a. Find every missing permission before changing anything.** Run a plan *as* the deploy account. Impersonation means your user borrows the account's identity, so you hit exactly the 403s CD would hit.

```powershell
# one-time: allow yourself to impersonate it
gcloud iam service-accounts add-iam-policy-binding sa-cloudbuild-deploy@gks-datalake-poc2-dev.iam.gserviceaccount.com `
  --member="user:<you>" --role="roles/iam.serviceAccountTokenCreator" --project gks-datalake-poc2-dev

cd terraform/shared
$env:GOOGLE_IMPERSONATE_SERVICE_ACCOUNT = "sa-cloudbuild-deploy@gks-datalake-poc2-dev.iam.gserviceaccount.com"
terraform init -backend-config=backend.hcl
terraform plan -var-file=terraform.tfvars -lock=false 2>&1 | Select-String "Error|403"
cd ../env; terraform init -reconfigure -backend-config=dev.backend.hcl
terraform plan -var-file=dev.tfvars -lock=false 2>&1 | Select-String "Error|403"
Remove-Item Env:GOOGLE_IMPERSONATE_SERVICE_ACCOUNT
```

Each 403 names a permission. Map it to the narrowest predefined role.

**1b. Add the roles** in [cloudbuild_main.tf:28](../../terraform/shared/cloudbuild_main.tf#L28) (`google_project_iam_member.cloudbuild_deploy`). Already known to be missing:

```hcl
    "roles/secretmanager.secretAccessor", # datastream_pg reads the poc-ops-db-datastream secret value
    "roles/pubsub.admin",                 # IAM members on the case-events topic, DLQ and subscription
```

Likely needed too (confirm with 1a; each covers getIamPolicy/setIamPolicy that editor lacks):

```hcl
    "roles/run.admin",                    # job IAM members (orchestrator invokes the simulator), and gcloud run jobs update in step 3
    "roles/storage.admin",                # bucket IAM members (CRM exports, dbt docs, tfstate)
    "roles/secretmanager.admin",          # secret IAM members (simulator password, etc.)
    "roles/datacatalog.categoryAdmin",    # policy tag IAM (POC D)
    "roles/bigquery.admin",               # dataset IAM, row access policies (POC D)
```

Simpler alternative for a throwaway sandbox: give the account `roles/owner` instead of the list. It's quicker but means anything merged to `main` can do anything in the project. Prefer the list.

**1c. Apply by hand** (as yourself) together with step 2, as one plan you review.

**Done when:** the impersonated plans in 1a run with **no 403 errors** in both `shared` and `env` (dev).

---

### Step 2: Let Terraform own the job, not the image (B2, B3, B5, B10)

**Why:** after this, `terraform apply` never changes which image a job runs, so no pipeline or tfvars value can roll a service back or forward by accident. The `image` value still matters once, when the job is first **created** (for example a new `int` environment), so it points at `:latest`, which every service pipeline pushes.

**2a. Simulator**, [shared/simulator.tf](../../terraform/shared/simulator.tf):

- Delete `variable "simulator_image"` (lines 21–24).
- Line 93: `image = var.simulator_image` →
  ```hcl
  # Only used when the job is created. After that the deploy-simulator pipeline sets the image (ignore_changes below).
  image = "${var.region}-docker.pkg.dev/${var.project_id}/poc/poc-source-simulator:${var.image_tag}"
  ```
  (`var.image_tag` is declared in `crm_exports.tf` with default `"latest"`.)
- Add to the job resource, next to `depends_on`:
  ```hcl
  lifecycle {
    # The image is deployed by cloudbuild/deploy-simulator.yaml (gcloud run jobs update), not by Terraform.
    # client/client_version are written by gcloud on update; ignoring them avoids a diff after every deploy.
    ignore_changes = [
      template[0].template[0].containers[0].image,
      client,
      client_version,
    ]
  }
  ```
- Update the header comment ("built by hand from simulator/ until CD, E2") to point at `cloudbuild/deploy-simulator.yaml`.

**2b. CRM loader**, [shared/crm_exports.tf:67](../../terraform/shared/crm_exports.tf#L67) `google_cloud_run_v2_job.crm_loader`: add the same three entries to its existing `lifecycle` block (keep the `precondition`).

**2c. dbt runner**, [env/dbt_runner.tf:13](../../terraform/env/dbt_runner.tf#L13): the same, in its existing `lifecycle` block.

**2d. Variables:** update both `image_tag` descriptions to say: *"Tag used only when the job is first created. After that the service's deploy pipeline sets the image; Terraform ignores it. Don't set this in tfvars."* Remove the stale `TF_VAR_image_tag` comment from `main.yaml` (main.yaml itself is retired in step 4).

**2e. tfvars:** delete the `simulator_image = ...` line (and its comment) from [terraform.tfvars](../../terraform/shared/terraform.tfvars). Fix the comment on the `cloudbuild_triggers_disabled` line so it says what the value does.

**2.5. Line endings (B8).** Add `.gitattributes` at the repo root:

```gitattributes
# Terraform heredocs and shell/YAML read by Linux containers must have LF endings
*.tf    text eol=lf
*.tfvars text eol=lf
*.yaml  text eol=lf
*.yml   text eol=lf
*.sh    text eol=lf
*.avsc  text eol=lf
```

then `git add --renormalize .`, commit, and check out again (`git rm --cached -r . ; git reset --hard`, only with a clean working tree). Run the next shared apply **from this LF checkout**, so the state matches what Cloud Build will see.

**2f. Plan and apply by hand** (together with step 1b and step 4's trigger resources):

```powershell
cd terraform/shared; terraform plan -var-file=terraform.tfvars -out=plan.out
```

Expected: **in-place updates** for IAM members, triggers, monitoring docs (one last time, because of line endings), and possibly the jobs' unrelated fields. **No `image` change and no job replacement.** Then `terraform apply plan.out`. Do the same in `terraform/env` with `dev.tfvars`.

**Done when:** after applying, a second `terraform plan` in shared and in env (dev) says **"No changes"**, and the live job images are unchanged (`gcloud run jobs list`).

---

### Step 3: One Cloud Build pipeline per service (B7, B9)

Create three files. In Cloud Build YAML, `$COMMIT_SHA` and `$PROJECT_ID` are filled in by Cloud Build. `${_NAME}` are our own substitutions. `$$x` is a plain shell variable (escaped).

**3a. Add the image label to [simulator/Dockerfile](../../simulator/Dockerfile)**, matching the other two images, right after `FROM`:

```dockerfile
ARG GIT_SHA=unknown
LABEL org.opencontainers.image.revision=$GIT_SHA \
      org.opencontainers.image.title="poc-source-simulator"
```

**3b. `cloudbuild/deploy-simulator.yaml`**

> The committed [deploy-simulator.yaml](../../cloudbuild/deploy-simulator.yaml) supersedes the snippet below: its test step installs `requirements-runtime.txt` + pytest instead of `requirements-dev.txt` (B16) and skips the two seed-only test files.

```yaml
# Deploy the source simulator on pushes to main that touch simulator/ (trigger poc-deploy-simulator).
# test -> build and push (:<sha> and :latest) -> point the Cloud Run job at :<sha> -> one smoke run.
# Run by hand: gcloud builds triggers run poc-deploy-simulator --branch=main
substitutions:
  _REGION: us-central1
  _REPO: poc
  _IMAGE: poc-source-simulator
  _JOB: poc-source-simulator
options:
  logging: CLOUD_LOGGING_ONLY
timeout: 1200s

steps:
  # Database tests skip themselves without SIM_TEST_PG (simulator/tests/conftest.py); the rest must pass.
  - id: test
    name: python:3.12-slim
    entrypoint: sh
    args:
      - -c
      - |
        set -eu
        pip install --quiet --no-cache-dir -r simulator/requirements-dev.txt
        python -m pytest simulator/tests -q

  - id: build-push
    name: gcr.io/cloud-builders/docker
    waitFor: [test]
    entrypoint: bash
    args:
      - -c
      - |
        set -eu
        img=${_REGION}-docker.pkg.dev/$PROJECT_ID/${_REPO}/${_IMAGE}
        docker build -f simulator/Dockerfile --build-arg GIT_SHA=$COMMIT_SHA -t "$$img:$COMMIT_SHA" -t "$$img:latest" simulator
        docker push "$$img" --all-tags

  - id: deploy
    name: gcr.io/google.com/cloudsdktool/cloud-sdk:slim
    waitFor: [build-push]
    entrypoint: bash
    args:
      - -c
      - |
        set -eu
        gcloud run jobs update ${_JOB} --region=${_REGION} --project=$PROJECT_ID \
          --image=${_REGION}-docker.pkg.dev/$PROJECT_ID/${_REPO}/${_IMAGE}:$COMMIT_SHA
        echo "deployed ${_JOB} -> $COMMIT_SHA"

  # One tick now, so a broken image fails this build instead of the next scheduled tick.
  - id: smoke
    name: gcr.io/google.com/cloudsdktool/cloud-sdk:slim
    waitFor: [deploy]
    entrypoint: bash
    args:
      - -c
      - |
        set -eu
        gcloud run jobs execute ${_JOB} --region=${_REGION} --project=$PROJECT_ID --wait
```

Optional upgrade: run the database tests too, by adding a `postgres:16` step started with `docker run -d --network=cloudbuild` and setting `SIM_TEST_PG` in the test step. Leave this for later.

**3c. `cloudbuild/deploy-crm-loader.yaml`**: same shape, with these differences:
- test: `pip install -r loaders/crm/requirements.txt pytest` and then `python -m pytest loaders/crm -q`. Treat exit code 5 (no tests collected) as a pass, like `pr.yaml` does.
- build: `docker build -f loaders/crm/Dockerfile --build-arg GIT_SHA=$COMMIT_SHA -t "$$img:$COMMIT_SHA" -t "$$img:latest" loaders/crm`, with `_IMAGE: crm-loader`.
- deploy: `gcloud run jobs update poc-crm-loader ...`.
- **No smoke run.** The loader needs `--bucket/--prefix/--project` arguments and writes `raw_crm`. The micro-batch workflow runs it.

**3d. `cloudbuild/deploy-dbt-runner.yaml`**:
- build: context is the **repo root**: `docker build -f dbt/Dockerfile --build-arg GIT_SHA=$COMMIT_SHA -t "$$img:$COMMIT_SHA" -t "$$img:latest" .`, with `_IMAGE: dbt-runner`.
- deploy: one image for every environment (the job sets `DBT_TARGET`). Skip environments that don't exist yet:
  ```bash
  for env in dev int; do
    job=poc-dbt-runner-$$env
    if gcloud run jobs describe "$$job" --region=${_REGION} --project=$PROJECT_ID >/dev/null 2>&1; then
      gcloud run jobs update "$$job" --region=${_REGION} --project=$PROJECT_ID --image="$$img:$COMMIT_SHA"
    else
      echo "SKIPPED $$job: not created yet"
    fi
  done
  ```
- After deploy, move the four dbt docs steps (`docs-dev`, `publish-docs-dev`, `docs-int`, `publish-docs-int`) over **unchanged** from `main.yaml`, with `waitFor: [deploy]`.
- No smoke run: `poc-micro-batch-dev` runs the job every 15 minutes.

**Done when:** each file runs successfully by hand **before** any trigger exists:
```powershell
gcloud builds submit --project gks-datalake-poc2-dev --config cloudbuild/deploy-simulator.yaml `
  --substitutions=COMMIT_SHA=$(git rev-parse HEAD) .
```
(`gcloud builds submit` doesn't fill in `COMMIT_SHA`, so pass it.) Running the simulator file this way **also fixes today's stale deploy (B2/B6)**.

---

### Step 4: The infra pipeline and the triggers (replaces `poc-main-deploy`)

**4a. `cloudbuild/infra.yaml`**: copy the `apply-shared`, `apply-dev` and `apply-int` steps from `main.yaml` with two changes:
- remove `env: ["TF_VAR_image_tag=$COMMIT_SHA"]` (Terraform no longer sets images),
- `apply-shared` gets `waitFor: ["-"]` (there are no image steps to wait for).

Then **delete `cloudbuild/main.yaml`**. Every step it had now lives in one of the four new files. Update [cloudbuild/README.md](../../cloudbuild/README.md) with the new file table.

**4b. Triggers in Terraform.** In [cloudbuild_main.tf](../../terraform/shared/cloudbuild_main.tf), replace `google_cloudbuild_trigger.main_deploy` with one `for_each` resource:

```hcl
locals {
  # One trigger per deployable unit. A push starts every trigger whose included_files it touches.
  # Each pipeline's own YAML is in its filter, so editing a pipeline redeploys with it.
  deploy_triggers = {
    "poc-deploy-simulator" = {
      config      = "cloudbuild/deploy-simulator.yaml"
      description = "Test, build and deploy poc-source-simulator on pushes touching simulator/"
      files       = ["simulator/**", "sql/g2/**", "cloudbuild/deploy-simulator.yaml"] # sql/g2: schema used by the simulator tests
    }
    "poc-deploy-crm-loader" = {
      config      = "cloudbuild/deploy-crm-loader.yaml"
      description = "Test, build and deploy poc-crm-loader on pushes touching loaders/crm/"
      files       = ["loaders/crm/**", "cloudbuild/deploy-crm-loader.yaml"]
    }
    "poc-deploy-dbt-runner" = {
      config      = "cloudbuild/deploy-dbt-runner.yaml"
      description = "Build and deploy poc-dbt-runner-{env}, publish dbt docs, on pushes touching dbt/ or orchestration/publish/"
      files       = ["dbt/**", "orchestration/publish/**", "cloudbuild/deploy-dbt-runner.yaml"] # the image copies orchestration/publish
    }
    "poc-infra-apply" = {
      config      = "cloudbuild/infra.yaml"
      description = "terraform apply shared -> dev -> int on pushes touching Terraform or files Terraform reads"
      files       = ["terraform/**", "orchestration/*.workflow.yaml", "cloudbuild/infra.yaml"] # workflow YAMLs are read with file()
    }
  }
}

resource "google_cloudbuild_trigger" "deploy" {
  for_each = local.deploy_triggers

  disabled        = var.cloudbuild_main_trigger_disabled
  project         = var.project_id
  name            = each.key
  description     = each.value.description
  filename        = each.value.config
  included_files  = each.value.files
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
```

The plan will show `poc-main-deploy` **destroyed** and four triggers **created**. That destroy is expected.

Check the filters against the repo whenever a new file is read by `file()` or copied by a Dockerfile. Today Terraform reads `terraform/shared/schemas/case_event.avsc` (already under `terraform/**`) and `orchestration/*.workflow.yaml`.

**Done when:** `gcloud builds triggers list --project gks-datalake-poc2-dev` shows the four new triggers (disabled) and no `poc-main-deploy`.

---

### Step 5: Enable and prove each trigger (B4). Human only.

1. In tfvars set `cloudbuild_main_trigger_disabled = false`, then plan and apply shared (only the trigger resources should change).
2. Prove each filter with a harmless commit, **one at a time**, waiting for each build:

| Commit touches | Expect to start | Expect NOT to start |
| --- | --- | --- |
| a comment in `simulator/cli.py` | `poc-deploy-simulator` | the other three |
| a comment in `loaders/crm/crm_loader.py` | `poc-deploy-crm-loader` | the other three |
| a comment in `dbt/dbt_project.yml` | `poc-deploy-dbt-runner` | the other three |
| a comment in a `terraform/shared/*.tf` | `poc-infra-apply` (plan shows "No changes" apart from that comment) | the service triggers |
| only `docs/**` | **nothing** | all four |

```powershell
gcloud builds list --project gks-datalake-poc2-dev --limit 5 `
  --format="table(id,status,substitutions.TRIGGER_NAME,substitutions.SHORT_SHA)"
```

**Done when:** every row behaves as expected, and every build is `SUCCESS`.

---

### Step 6: Verify the simulator is live and generating data (today's priority 2)

```powershell
$P="gks-datalake-poc2-dev"
# 1. Job points at the newest simulator commit
gcloud run jobs describe poc-source-simulator --region us-central1 --project $P `
  --format="value(spec.template.spec.template.spec.containers[0].image)"
git log -1 --format=%H -- simulator/          # must equal the tag above
# 2. Latest executions succeeded
gcloud run jobs executions list --job poc-source-simulator --region us-central1 --project $P --limit 3
# 3. Errors in the last 30 minutes
gcloud logging read 'resource.type="cloud_run_job" AND resource.labels.job_name="poc-source-simulator" AND severity>=ERROR' `
  --project $P --freshness=30m --limit 20
# 4. A9 output is arriving
bq query --project_id=$P --use_legacy_sql=false `
  "SELECT COUNT(*) n, MAX(_PARTITIONTIME) FROM sim_g2_datalake.wheel_event"
```

Also check the other outputs that [simulator.tf:5](../../terraform/shared/simulator.tf#L5) lists: G2 changes in `poc-ops-db`, case events on the topic (if `simulator_case_topic` is set), and the CRM export in the bucket. Adjust the BigQuery query to the table's real time column if `_PARTITIONTIME` doesn't exist.

**Done when:** image tag = latest simulator commit, at least two scheduled ticks succeed in a row, there are no ERROR logs, and new rows appear in `sim_g2_datalake`.

---

## 6. Things to watch after go-live

- **Code and infra in one push.** If a commit adds an env var in Terraform *and* code that needs it, the service and infra triggers run **in parallel**, so the new code may run before the env var exists. Either make the code tolerate the missing var (default value), or push the Terraform change first and the code second.
- **Two quick pushes to one service.** Two builds of the same trigger can finish out of order, and the older image would win. Rare in a sandbox. If it happens, run the trigger again on `main` (section 7).
- **Creating a new environment (int, E9).** The new job is created with `:latest`. Make sure each service pipeline has run at least once, so `:latest` exists for the simulator (today it doesn't).
- **Something changed by hand.** `gcloud run jobs update --image` by hand is now the *normal* way images change, and Terraform won't undo it. Any other field changed by hand (env vars, SA) **will** be reverted by the next infra apply.

---

## 7. Rollback

Every image is kept in Artifact Registry under its commit SHA, so a rollback is a single command and needs no build:

```powershell
gcloud artifacts docker images list us-central1-docker.pkg.dev/gks-datalake-poc2-dev/poc/poc-source-simulator --include-tags --limit 10
gcloud run jobs update poc-source-simulator --region us-central1 --project gks-datalake-poc2-dev `
  --image us-central1-docker.pkg.dev/gks-datalake-poc2-dev/poc/poc-source-simulator:<previous-sha>
```

To redeploy the current `main` without a code change: `gcloud builds triggers run poc-deploy-simulator --branch=main --project gks-datalake-poc2-dev`.

Emergency stop for all CD: set `cloudbuild_main_trigger_disabled = true` and apply shared, or disable the triggers directly in the console.

---

## 8. Reference: answering "what is deployed?"

```powershell
gcloud run jobs list --project gks-datalake-poc2-dev --region us-central1 `
  --format="table(metadata.name,spec.template.spec.template.spec.containers[0].image)"
```

The tag is the full commit SHA: `git show <sha>` shows the code. Images built before this change may show a `@sha256:` digest instead. Find their tag with `gcloud artifacts docker images list ... --include-tags`.

---

## 9. Optional follow-ups (not needed for CD to work)

| ID | What | Why |
| --- | --- | --- |
| C1 | Add a push trigger `poc-main-checks` that runs `pr.yaml` on every push (with `_PR_NUMBER=main`), or delete `poc-pr-checks` | Today no repo-wide checks run, because there are no PRs (B7) |
| C2 | Postgres sidecar in `deploy-simulator.yaml` so the DB tests run | They're skipped in CI today |
| C3 | Delete the unused `terraform/modules/run_jobs/` | Duplicate definitions (B11) |
| C4 | Delete `hello-job` after confirming nobody uses it | Stray job, not in Terraform |
| C5 | Move from first-generation GitHub triggers (`github {}`) to a 2nd-gen repository connection | Google's recommended path. Not urgent |

---

## 10. Checklist

- [ ] Step 1: impersonated plans show no 403 in shared and env (dev)
- [ ] Step 2: `ignore_changes` on 3 jobs, `simulator_image` removed, `.gitattributes` added. Second plan says "No changes"
- [ ] Step 3: 3 service pipelines run successfully by hand. **Simulator now on the latest commit**
- [ ] Step 4: `infra.yaml` added, `main.yaml` deleted, 4 triggers created (disabled), README updated
- [ ] Step 5: triggers enabled, the 5 filter tests behave as expected
- [ ] Step 6: simulator verified generating data
- [ ] POC A guide updated (17.0 log, 5.1 status, section 21)

---

## 11. Decisions

| Date | Decision | Who |
| --- | --- | --- |
| 2026-11-30 | Per-service push triggers with `included_files`. Terraform ignores job images; deploy pipelines set them with `gcloud run jobs update` | Team |
| 2026-11-30 | **The single `poc-main-deploy` trigger and `cloudbuild/main.yaml` are deprecated** and removed by this branch (agreed with Vaibhav, who had enabled it in `18f5373`) | Team |
| 2026-11-30 | Triggers on **push to `main`**, not on a "PR merged" event: Cloud Build has no separate merge event (a merge *is* a push to `main`), and the team commits straight to `main` | Team |
| 2026-11-30 | Deploy triggers stay **on hold** (`cloudbuild_main_trigger_disabled = true`) until the first apply and hand-run deploys pass. `poc-pr-checks` stays off | Team |
| 2026-11-30 | Work goes on branch `feat/cicd-per-service-deploy`, not straight to `main`. The human merges and applies | Team |
| 2026-11-30 | The POC D changes that were committed but not yet applied (10 dataset IAM members in dev, `iamcredentials` audit config in shared) go live with this apply. Owners confirmed they are ready | POC D owners |
| 2026-11-30 | Simulator fixes B13 and B14 were told to their authors. B17 and B18 were fixed on this branch (no hand-off needed) | Team |
| 2026-11-30 | **Plan on the pull request, apply on merge** (common industry pattern). Every PR to `main` gets `terraform plan` of shared, dev, int as one PR comment; `poc-infra-apply` applies on merge. Replaces "commit straight to `main`" once `main` is protected (section 14) | Team |
| 2026-11-30 | The PR comment lists changed resources only; the attribute-level diff stays in the build log, because the repository is public. The script checks visibility on every run and adds the full diff only for a private repository | Team |
| 2026-11-30 | **The repository stays public**: GitHub branch protection is free only for public repositories | Vaibhav |
| 2026-11-30 | **Triggers switched on in the branch** (`cloudbuild_main_trigger_disabled = false`, `cloudbuild_pr_plan_disabled = false`): created enabled by the first apply. First runs started by hand with `gcloud builds triggers run` (section 13, steps 5–6). `poc-pr-checks` stays off | Team |
| 2026-11-30 | The PR comment token is optional: without it the PR check still plans and gates and prints the comment in its log | Team |
| 2026-11-30 | `sa-cloudbuild` narrowed: secret values only for the 4 named secrets, state bucket read-only | Team |
| 2026-12-01 | `poc-night-off` and `poc-morning-on` get `ignore_changes = [paused]`, like watchdog and micro-batch: Terraform sets `paused` only at creation; pausing and resuming is done with gcloud, and no apply (including `poc-infra-apply` on merge) changes it | Team |

## 12. Implementation log

All on 2026-11-30, branch `feat/cicd-per-service-deploy` (from `main` at `18f5373`). Nothing was pushed or applied by
the agent; every GCP command it ran was read-only.

| # | What was done | Evidence / result |
| --- | --- | --- |
| 1 | Checked live state: job images, Artifact Registry tags, triggers, schedulers, recent builds | Section 2. Simulator on `b2ec315`; crm-loader and dbt-runner on hand-set digests; tick ENABLED |
| 2 | Read the logs of the failed `poc-main-deploy` runs (26 Nov, and `ac4de2da` on `18f5373` today) | All failed at `apply-shared` with 403s on Pub/Sub IAM (and, on 26 Nov, the Datastream secret). Bug B1 |
| 3 | Added 6 roles to `sa-cloudbuild-deploy`, one per resource-level IAM type in the code (`cloudbuild_main.tf`) | Plan shows 6 `google_project_iam_member` to add |
| 4 | Tried step 1a (plan as the deploy SA). The agent did **not** run the Token Creator grant (it needs the human) | `iam.serviceAccounts.getAccessToken` denied, as expected. Procedure: section 13, step 5 |
| 5 | Added `lifecycle.ignore_changes` on the image of `poc-source-simulator`, `poc-crm-loader` and `poc-dbt-runner-<env>`. Removed `simulator_image` from code and tfvars; the simulator image is built from `var.image_tag` (`latest`), used only when the job is created | Plan: no `image` change on any job |
| 6 | Found `sim_g2_datalake` exists but isn't in state (the plan wanted to create it, which fails with 409). Added an `import` block | Plan: `1 to import` |
| 7 | Found the simulator job lacks A9's `G2DL_*` env vars and dataset grant (B15). No code change needed: the apply adds them | Plan: `+ env G2DL_PROJECT`, `+ G2DL_DATASET`, dataset IAM member to add |
| 8 | Added `.gitattributes` (LF for `*.tf`, `*.tfvars`, `*.hcl`, `*.sh`, `*.avsc`, workflow YAMLs, `cloudbuild/*.yaml`) and converted those files. Teammates' CRLF dbt and simulator files were deliberately left alone | `git ls-files --eol`: 74 files `i/lf w/lf attr/text` |
| 9 | Checked the extra plan changes caused by line endings | 4 alert policy `documentation` fields and the case-event schema `definition`: the only difference is `\r\n` → `\n` |
| 10 | Wrote `deploy-simulator.yaml`, `deploy-crm-loader.yaml`, `deploy-dbt-runner.yaml` and `infra.yaml`; deleted `main.yaml`; created 4 triggers via `for_each` with `included_files`; updated the README and old references | `yaml.safe_load` OK; `terraform fmt -check` and `validate` OK |
| 11 | Ran the simulator tests the way the pipeline does, in `python:3.12-slim` | Found B13 (image would crash) and B16 (private registry). Fixed B13 in `cli.py` and B14 in `requirements-runtime.txt`; the pipeline installs the runtime requirements |
| 12 | Built the simulator image locally (not pushed) | `python -m simulator --help` works; `simulator.cli`, `tick`, `wheel_writer` and `google.cloud.bigquery` import; revision label set |
| 13 | Ran the CRM loader tests the way its pipeline does | 25 passed |
| 14 | Pulled `18f5373` (Vaibhav: `cloudbuild_main_trigger_disabled`, `poc-main-deploy` enabled). Merged by hand: his switch now drives the 4 push triggers and is set to `true`; `cloudbuild_triggers_disabled` now covers `poc-pr-checks` only | Plan: `main_deploy` (enabled) destroyed, 4 triggers created with `disabled = true` |
| 15 | Committed `47fc412` on the branch | 21 files |
| 16 | Fixed B17 (`plant_issues` always plants when asked) and B18 (export files written as bytes); removed the deselect from `deploy-simulator.yaml` | Simulator tests: Windows 48 passed / 9 skipped; Linux (as CI) 41 passed / 6 skipped; 0 failed, 0 deselected |
| 17 | Rewrote the status section as a record (sections 11–13) and committed (`44f22ee`) | This file |
| 18 | Checked what PR plans already had: `pr.yaml` planned on PRs; `sa-cloudbuild` has the read roles (viewer, securityReviewer, secretAccessor, state bucket) and its last PR build passed every Terraform step. Repo found to be **public** (GitHub API answers without login) | `gcloud projects get-iam-policy`, build `9d7a35a3` |
| 19 | Added `poc-pr-terraform-plan` (trigger, off), `pr-terraform-plan.yaml`, `post_plan_comment.py` + 6 tests, empty secret `github-pr-comment-token`; removed the Terraform steps from `pr.yaml` | `scripts/ci`: 70 passed. `terraform validate`, `fmt` OK |
| 20 | Found and fixed in the new pipeline: copying `terraform/env` to `/tmp` (the trick `pr.yaml` used for int) breaks the relative module and `file()` paths; replaced by one `TF_DATA_DIR` per stack. Also each step creates the results folder itself, and the script prints UTF-8 on any console | Dry run below |
| 21 | Dry run of the pipeline's own shell steps on this machine against real state (read-only, no comment posted) | shared `1 import, 12 add, 8 change, 1 destroy` (before adding the trigger and secret), dev `10 add, 1 change`, int skipped, gate green, comment rendered as in 14.1 |
| 22 | Plan of shared with the new trigger and secret | `1 import, 14 add, 9 change, 1 destroy` (+ trigger, + secret, `poc-pr-checks` description) |
| 23 | Committed `cfa5dbd`. Merged `origin/main` (`0bd62da`, Neha: night-off/morning-on workflows) into the branch; normalized those two YAMLs to LF (line endings only, `git diff --ignore-all-space` empty) | `b86db35`, `dd31642` |
| 24 | Fixed B19 (cpu as millicores, container `name` ignored) | Plan: crm-loader job gone from the plan; simulator job only `+ G2DL_*` env vars |
| 25 | Comment script: full diff (```diff, markers moved to column 0) only when GitHub reports the repo private; cut to fit 60,000 characters. Pipeline reads the token with gcloud in its own step, so a missing token no longer fails the build. `cloud-sdk:slim` has no python3, so the token is handed to the Python step through a private workspace file deleted on read | `test_post_plan_comment.py` 11 passed; comment step run in `python:3.12-slim` without token: prints, `NOT POSTED`, exit 0 |
| 26 | Switched the triggers on in `terraform.tfvars` | Plan: 5 triggers `+ disabled = false` |
| 27 | A plan of shared failed once: `failed to get database: g2` / `connection refused` on `postgres`. Cause: `poc-ops-db` was being stopped/started (night-off test at 11:36 UTC failed). Re-run with the instance RUNNABLE: OK. Documented in 13 step 3 and 14.5. All schedulers found PAUSED | `gcloud sql instances describe`, `gcloud scheduler jobs list` |
| 28 | Read-only plans | shared `1 import, 14 add, 8 change, 1 destroy`; dev `10 add, 1 change, 0 destroy` |
| 29 | Narrowed `sa-cloudbuild` (the PR build account): secret values per named secret (3 DB passwords the plan must read + the GitHub token) instead of project-wide; state bucket `objectViewer` instead of `objectUser` (a PR build can no longer overwrite or delete state). Found while doing it: the plan reads **all three** DB password secrets (`google_secret_manager_secret_version.db` refresh), and those passwords are also in the state as `random_password` | Plan: shared `1 import, 19 add, 8 change, 3 destroy` |

**Read-only plans at the time of commit (as the human user, `-lock=false`):**

- `shared`: **1 import, 19 add, 8 change, 3 destroy** (row 29).
  - Destroy: `google_cloudbuild_trigger.main_deploy`; `sa-cloudbuild`'s project-wide `secretAccessor`; its state bucket grant (replaced: objectUser → objectViewer).
  - Add: 4 deploy triggers and `poc-pr-terraform-plan` (all **enabled**), secret `github-pr-comment-token` (empty), 6 deploy SA roles, the simulator dataset grant, `module.audit_sink...iamcredentials[0]`.
  - Change: `poc-pr-checks` (description), the simulator job (`G2DL_*` env vars), `sim_g2_datalake`
    labels and description, 4 alert policies and the case-event schema (line endings only).
- `env` (dev): **10 add, 1 change, 0 destroy.**
  - Add: 10 `module.security` dataset IAM members.
  - Change: `poc-dbt-runner-dev` labels, `deletion_protection` true → false.

### 2026-12-01: merge and rollout (sections 13 and 14.3)

| # | What was done | Evidence / result |
| --- | --- | --- |
| 30 | PR #8 (`feat/cicd-per-service-deploy`) blocked: branch protection required `poc-pr-checks`, which is disabled, and `poc-pr-terraform-plan` didn't exist yet. Required check removed by the repository admin; merged as `11a615b` | Note added to 13, step 2 |
| 31 | Shared plan before apply: `1 import, 19 add, 9 change, 3 destroy`. The extra change: `poc-night-off` `paused = false -> true` (resumed by hand, tfvars says paused). The 3 destroys as expected | `terraform show shared.tfplan` |
| 32 | Applied shared. Everything applied except `module.audit_sink.google_project_iam_audit_config.iamcredentials[0]`: `400 Service iamcredentials.googleapis.com does not exist or does not support service level configuration`. Re-plan: `1 to add` (that resource only) | 5 triggers enabled, `poc-main-deploy` gone, secret `github-pr-comment-token` created |
| 33 | Applied dev: `10 add, 1 change, 0 destroy` as expected (`module.security` dataset IAM members; `poc-dbt-runner-dev` labels, `deletion_protection`; no image change) | Re-plan: No changes |
| 34 | GitHub token (fine-grained, this repository, Pull requests: Read and write) added to `github-pr-comment-token` as version 1. **Expires 2027-03-01** (90 days, 14.3: renew before then) | `gcloud secrets versions list`: version 1 enabled |
| 35 | PR #9: audit config service changed to `iam.googleapis.com` (`d03fdcc`). First PR plan (`dddc0601`) passed but printed `NOT POSTED`: the trigger passed `_PR_NUMBER = 0`. Fixed in `1072edf`: the script finds the PR from `$COMMIT_SHA` when the number is 0 | Build `764fe769`: `PR comment created on ...#9` |
| 36 | PR #9 merged (`606156e`). `poc-infra-apply` ran on its own: deploy SA permissions OK, audit config created (step 5) | Build `f3449e39` SUCCESS |
| 37 | First deploy of each service by hand (step 6) | Builds `8062c539` simulator, `d33978a6` crm-loader, `8afce41d` dbt-runner: all SUCCESS. `poc-source-simulator`, `poc-crm-loader`, `poc-dbt-runner-dev` all on `:606156e08fb1…` (B2 fixed: simulator no longer on `b2ec315`) |
| 38 | `ignore_changes = [paused]` added to the `poc-night-off` and `poc-morning-on` scheduler jobs (decision 2026-12-01). `id.slice(0:8)` in the runbook's `gcloud builds list` replaced by `id` (it printed the ID as a list of characters) | `terraform validate` OK; shared plan: No changes |

Still open: step 7 (all schedulers paused; resume `poc-simulator-tick` when the team agrees, then check ticks and
`wheel_event`); `poc-pr-terraform-plan` as the required check on `main` (14.3 step 4); a second push to a PR updating
the same comment (not yet seen).

## 13. Merge and deploy runbook

Run these from the repo root in PowerShell, as a user with Owner (or equivalent) on `gks-datalake-poc2-dev`. Record
each step's outcome in section 12 as you go. The triggers are **switched on in this branch**
(`cloudbuild_main_trigger_disabled = false`, `cloudbuild_pr_plan_disabled = false`), so they're created enabled by
step 3.

### What happens when the branch is merged

| Moment | What runs | Why |
| --- | --- | --- |
| Step 2: push of the merge to `main` | Only the **old** `poc-main-deploy` (still enabled in GCP). It fails at once: `cloudbuild/main.yaml` no longer exists in that commit. Nothing is built or applied | The new triggers don't exist yet: they are Terraform resources, created only by step 3 |
| Step 3: `terraform apply` in shared | Creates the 5 new triggers (enabled), deletes `poc-main-deploy`, adds the deploy SA roles, A9's env vars and grant, etc. **Starts no build**: creating a trigger never runs it | |
| Steps 5–6 | You start each new pipeline once by hand (`gcloud builds triggers run`) | Nothing builds the new images until something runs the triggers |
| Afterwards | Every push to `main` starts the triggers whose paths it touches; every PR to `main` gets a plan | |

### Step 1: update the branch

```powershell
git switch feat/cicd-per-service-deploy
git fetch origin; git merge origin/main          # resolve conflicts, if any
terraform fmt -check -recursive terraform
```

If the merge touched `terraform/` or `orchestration/*.workflow.yaml`, run both plans (steps 3–4, `plan` only) and
compare them with the expected counts below.

### Step 2: merge into main and push

```powershell
git switch main; git pull --ff-only
git merge --no-ff feat/cicd-per-service-deploy
git push origin main
```

Expected: one `poc-main-deploy` build that fails immediately (see the table above).

**Merging through a pull request instead:** if branch protection on `main` requires `poc-pr-checks`, the PR waits
forever ("Expected — Waiting for status to be reported"): that trigger is disabled, and `poc-pr-terraform-plan` doesn't
exist until step 3. A repository admin removes `poc-pr-checks` from the required checks first, and after the first PR
plan has run, adds `poc-pr-terraform-plan (gks-datalake-poc2-dev)` instead (14.3 step 4). Seen on 2026-12-01.

### Step 3: apply shared

**First check the Cloud SQL instance is running.** Terraform reads the `g2` database and the `postgres` user in it;
while night-off has the instance stopped, the plan fails with `connection refused` / `failed to get database`.

```powershell
gcloud sql instances describe poc-ops-db --project gks-datalake-poc2-dev --format="value(state,settings.activationPolicy)"
# must be: RUNNABLE  ALWAYS
cd terraform/shared
terraform init -reconfigure -backend-config=backend.hcl
terraform plan -var-file=terraform.tfvars -out=shared.tfplan
```

Expect **`1 to import, 19 to add, 8 to change, 3 to destroy`**. The 3 destroys are exactly:
`google_cloudbuild_trigger.main_deploy`, `google_project_iam_member.cloudbuild["roles/secretmanager.secretAccessor"]`
(replaced by per-secret grants) and `google_storage_bucket_iam_member.cloudbuild_state` (`must be replaced`: role
objectUser → objectViewer). Nothing else may be destroyed or replaced. Anything else: stop. Then:

```powershell
terraform apply shared.tfplan
```

Apply from this checkout (LF line endings via `.gitattributes`).

### Step 4: apply env (dev)

```powershell
cd ../env
terraform init -reconfigure -backend-config=dev.backend.hcl
terraform plan -var-file=dev.tfvars -out=dev.tfplan      # expect 10 to add, 1 to change, 0 to destroy
terraform apply dev.tfplan
cd ../..
```

Then run both plans once more: both should say **No changes**.

### Step 5: prove Cloud Build can run Terraform

Run the real CD pipeline once. Right after steps 3–4 there's nothing left to change, so it's a safe test of the deploy
account's permissions (it replaces the impersonation check of the earlier plan):

```powershell
gcloud builds triggers run poc-infra-apply --branch=main --project gks-datalake-poc2-dev
gcloud builds list --project gks-datalake-poc2-dev --limit 3 `
  --format="table(id,status,substitutions.TRIGGER_NAME,createTime.date('%H:%M'))"
```

**Done when** the build is `SUCCESS` and its log shows `No changes` (or `0 added, 0 changed, 0 destroyed`) for shared
and dev. A `403`: note the permission, add the narrowest role containing it to
`google_project_iam_member.cloudbuild_deploy` in `cloudbuild_main.tf`, apply shared as yourself, run again.

### Step 6: first deploy of each service

```powershell
$P = "gks-datalake-poc2-dev"
gcloud builds triggers run poc-deploy-simulator  --branch=main --project $P   # test, build, deploy, one smoke tick
gcloud builds triggers run poc-deploy-crm-loader --branch=main --project $P
gcloud builds triggers run poc-deploy-dbt-runner --branch=main --project $P   # also publishes dbt docs
gcloud builds list --project $P --limit 5 --format="table(id,status,substitutions.TRIGGER_NAME)"
```

**Done when** all three are `SUCCESS`, and `gcloud run jobs list --project $P --region us-central1` shows every job's
image tagged with the merge commit's full SHA.

### Step 7: verify the simulator

All schedulers were found **paused** on 2026-11-30 (night-off testing). Resume the tick if the team agrees:
`gcloud scheduler jobs resume poc-simulator-tick --location us-central1 --project gks-datalake-poc2-dev`.

```powershell
$P = "gks-datalake-poc2-dev"
gcloud run jobs describe poc-source-simulator --region us-central1 --project $P `
  --format="value(spec.template.spec.template.spec.containers[0].image)"      # ends in the commit SHA
gcloud run jobs executions list --job poc-source-simulator --region us-central1 --project $P --limit 3
gcloud logging read 'resource.type="cloud_run_job" AND resource.labels.job_name="poc-source-simulator" AND severity>=ERROR' `
  --project $P --freshness=30m --limit 20
bq query --project_id=$P --use_legacy_sql=false "SELECT COUNT(*) AS n FROM sim_g2_datalake.wheel_event"
```

**Done when** the image is the new SHA, two ticks in a row succeed, there are no ERROR logs, and `wheel_event` grows
between ticks. Then update the POC A guide (17.0 log, 5.1 status, section 21).

### Step 8: PR plan comments

Section 14.3: token, test PR, branch protection.

### If something goes wrong

- **A plan shows an unexpected destroy or replace:** don't apply. Note it here and ask.
- **The simulator is broken after step 6:** `gcloud run jobs update poc-source-simulator --region us-central1 --project gks-datalake-poc2-dev --image us-central1-docker.pkg.dev/gks-datalake-poc2-dev/poc/poc-source-simulator:b2ec315`
- **A deploy trigger misbehaves:** set `cloudbuild_main_trigger_disabled = true`, apply shared (or disable the trigger
  in the console for an immediate stop).

## 14. Terraform plan as a pull request comment

**Decision (2026-11-30):** the team moves to the common industry pattern: **plan on the pull request, apply on merge.**
The repository stays **public**: GitHub's branch protection is free only for public repositories (decided by Vaibhav).

```
branch ──► pull request to main ──► poc-pr-terraform-plan (as sa-cloudbuild, read-only)
                                      fmt + plan shared, dev, int ──► one comment on the PR (updated on every push)
reviewer reads code + plan comment, approves
merge ──► push to main ──► poc-infra-apply (as sa-cloudbuild-deploy) ──► terraform apply
                       └─► poc-deploy-<service> for the services the change touches
```

### 14.1 What is in the repo

| Piece | File | What it does |
| --- | --- | --- |
| Trigger `poc-pr-terraform-plan` | [cloudbuild_triggers.tf](../../terraform/shared/cloudbuild_triggers.tf) | Pull requests to `main`, **every** PR (no `included_files`: a required check must always report, or GitHub waits for it forever). Runs as `sa-cloudbuild` (read-only). Switch: `cloudbuild_pr_plan_disabled` |
| Pipeline | [pr-terraform-plan.yaml](../../cloudbuild/pr-terraform-plan.yaml) | `fmt` → `plan-shared`, `plan-dev`, `plan-int` in parallel (`-lock=false`, own `TF_DATA_DIR` each) → `token` → `comment` → `gate` |
| Comment script | [post_plan_comment.py](../../scripts/ci/post_plan_comment.py), tests in `test_post_plan_comment.py` | Builds the comment and creates it, or edits this check's earlier comment (found by a hidden marker) |
| Secret `github-pr-comment-token` | `cloudbuild_triggers.tf` | Created **empty** by Terraform; the token is added by hand (14.3), so it is never in code or state. **Optional**: without a version, the build still plans and gates, and prints the comment in its log |
| `pr.yaml` | [pr.yaml](../../cloudbuild/pr.yaml) | Terraform steps removed (now in the pipeline above); keeps pytest, rule checks, dbt CI. Trigger `poc-pr-checks` stays off (its dbt step last failed on 26 Nov) |

**What the comment shows:** a table per stack (✅ no changes, 📝 changes, ⚠️ destroys or replaces, ❌ failed, ➖ skipped),
a warning listing every resource that would be destroyed or replaced, and per stack the list of resources that change
(`... will be created / updated in-place / destroyed`).

**Public repository, so no attribute diff in the comment.** The script asks GitHub for the repository's visibility on
every run. Public (today): the comment has the resource list only; the attribute-level diff is in the linked build
log, which needs access to the GCP project (reviewers need `roles/cloudbuild.builds.viewer` and
`roles/logging.viewer`). Private (if that ever changes): the full diff is added, collapsed, cut to fit GitHub's 65,536
character limit. Secret values never appear either way (`(sensitive value)`).

**When the check is red:** `terraform fmt` is off, or a plan failed (error text in the comment). A plan **with changes**
is green: changes are what a PR is for; the reviewer judges them.

**When the comment is missing:** no token yet, or it's wrong or expired. The build log prints `NOT POSTED: ...` and the
whole comment; the check result doesn't depend on the comment.

### 14.2 Security notes (public repository)

- **Pull requests from forks:** the triggers use `COMMENTS_ENABLED_FOR_EXTERNAL_CONTRIBUTORS_ONLY`. A PR from someone
  without write access doesn't build until a collaborator comments `/gcbrun`. **Read that PR's changes to
  `cloudbuild/`, `scripts/` and `terraform/` before commenting**: the build runs the PR's own pipeline file, as
  `sa-cloudbuild`, which can read the GitHub token, the three database passwords (needed to plan) and the Terraform
  state (which also holds those passwords).
- The token can only comment on pull requests of this one repository (14.3), and it expires.
- `sa-cloudbuild` stays read-only: it plans, never applies. Its secret access is granted per secret (the 3 DB
  passwords and the GitHub token, `cloudbuild_sa.tf`), so a secret added later is not readable by PR builds unless
  granted on purpose. The state bucket is read-only for it (`objectViewer`): a PR build can't overwrite or delete
  state. If the first PR plan fails at `terraform init` with a 403 on the bucket, the role needs `storage.buckets.get`
  too: add `roles/storage.legacyBucketReader` on the bucket (still read-only).
- Everything in the repository is world-readable: never commit secrets, tokens or plan files (`plan.out` and
  `*.tfplan` are in `.gitignore`).

### 14.3 Rollout (after section 13; record each in section 12)

**1. Create the GitHub token** (Vaibhav, as repository owner: a fine-grained token can only be given access to
repositories its creator owns).

GitHub → profile picture → Settings → Developer settings → Personal access tokens → **Fine-grained tokens** →
Generate new token:

| Field | Value |
| --- | --- |
| Token name | `poc-pr-terraform-plan` |
| Expiration | 90 days (write the date in section 12; renew before it: steps 1 and 2 again) |
| Resource owner | `VaibhavYadav1` |
| Repository access | **Only select repositories** → `platform-data-lake-poc` |
| Repository permissions | **Pull requests: Read and write**. Metadata: Read is added automatically (the script uses it to check visibility). Nothing else |
| Account permissions | none |

Comments appear under Vaibhav's name. For a neutral name, use a separate "bot" GitHub account with write access to the
repo instead; it then needs a **classic** token with scope `public_repo` (fine-grained tokens don't cover another
user's personal repository).

If the build log ever says `NOT POSTED: GitHub API 403`, add **Issues: Read and write** to the token (GitHub accepts
either permission for PR comments, depending on the endpoint).

The token is only ever typed into Secret Manager (step 2). Don't paste it into chat, email, an issue or a file.

**2. Put the token into Secret Manager** (anyone with Secret Manager admin on the project).
`Read-Host -AsSecureString` keeps it off the screen and out of the shell history:

```powershell
$s = Read-Host "GitHub token" -AsSecureString
[System.Net.NetworkCredential]::new("", $s).Password |
  gcloud secrets versions add github-pr-comment-token --data-file=- --project gks-datalake-poc2-dev
Remove-Variable s
gcloud secrets versions list github-pr-comment-token --project gks-datalake-poc2-dev   # one ENABLED version
```

(The script strips the newline PowerShell adds.) Rotate: add a new version the same way (builds read `latest`), then
`gcloud secrets versions disable <n> --secret github-pr-comment-token --project gks-datalake-poc2-dev`.

**3. Test with a throwaway PR.**

```powershell
git switch main; git pull --ff-only
git switch -c test/pr-plan-comment
# change one comment line in any file
git commit -am "test: PR plan comment"; git push -u origin test/pr-plan-comment
```

Open the PR on GitHub. Within ~3 minutes expect a check `poc-pr-terraform-plan (gks-datalake-poc2-dev)` and a comment
"Terraform plan for `<sha>`" with ✅ No changes for shared and dev. Push a second commit: the **same** comment updates.
Close the PR without merging and delete the branch.

No build at all: check the Cloud Build GitHub app has access to the repository (GitHub → Settings → Applications →
Google Cloud Build → Configure) and that the trigger is enabled
(`gcloud builds triggers describe poc-pr-terraform-plan --project gks-datalake-poc2-dev`).

**4. Protect `main`** (Vaibhav: repository Settings → Branches → Add branch protection rule, pattern `main`; the check
is only offered once it has run, so after step 3):

| Setting | Value | Why |
| --- | --- | --- |
| Require a pull request before merging | on, 1 approval | the plan is read by someone other than the author |
| Require status checks to pass | on, select `poc-pr-terraform-plan (gks-datalake-poc2-dev)` | no merge with a failed plan |
| Require branches to be up to date before merging | on | the plan in the comment is then the plan of what `main` becomes |
| Allow bypass | your choice; for a POC, letting admins bypass is a sensible escape hatch | |

### 14.4 Day-to-day workflow

1. `git switch -c <topic>`, change code, push the branch, open a PR to `main`.
2. Wait for the comment. Read it: is every listed resource expected? Any ⚠️ destroy/replace must be explained in the PR.
   For the attribute-level diff, open the build log link.
3. Reviewer approves (code **and** plan). If `main` moved, update the branch (GitHub "Update branch"): the plan re-runs
   and the comment updates.
4. Merge. `poc-infra-apply` applies; service triggers deploy what changed. Check the builds in Cloud Build history.
5. A change that needs infrastructure **and** code (e.g. a new env var plus the code reading it): both run in parallel
   on merge. Make the code tolerate the missing setting, or merge the Terraform PR first and the code PR second.

### 14.5 Limits to know

- **Cloud SQL must be running.** The plan reads the `g2` database and `postgres` user inside `poc-ops-db`. While
  night-off has the instance stopped (evenings, weekends), PR plans and `poc-infra-apply` fail with
  `connection refused` / `failed to get database`. Re-run after morning-on (`/gcbrun` on the PR, or
  `gcloud builds triggers run poc-infra-apply --branch=main`). A permanent fix would be to stop Terraform reading
  inside the database (for example, managing that database and user outside this stack); not done yet.
- **The plan in the comment is not the exact plan that is applied.** `poc-infra-apply` plans again at merge time. With
  "up to date before merging" they normally match; a manual change in GCP in between can still make them differ. The
  apply build log shows what was really done.
- `-lock=false`: a PR plan run during someone's apply may show a half-applied state. Re-run the check afterwards.
- Two PRs that both change Terraform each show their own plan against today's GCP; after the first merges, the second
  must update its branch to see a correct plan.
