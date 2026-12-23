# Deploying GD Arena

Nothing here has been deployed. The code is ready to be, and this page says how,
and what has not been proven yet.

## What runs where

| Part | Runs as | Code |
| --- | --- | --- |
| Web | ECS Fargate | `frontend/` |
| API | ECS Fargate | `services/main.py` |
| Realtime gateway (`/ws/*`) | ECS Fargate, same image as the API | `services/main.py` |
| Ticker, observer, evaluation | ECS Fargate (evaluation on Spot) | `services/workers/` |
| Panel workers | ECS on EC2 | `services/panel_worker/` |
| Media | LiveKit on EC2, TURN over TLS on 443 | `infra/terraform/modules/media` |
| Data | RDS PostgreSQL, ElastiCache, S3, SQS, Secrets Manager, KMS | `modules/data` |
| Scheduled | retention daily, synthetic room every 10 minutes | `modules/services` |

## Try the split services on one machine

```
docker compose -f infra/docker-compose.app.yml up --build
```

Open http://localhost:5214. For rooms with AI seats, set `LIVEKIT_NODE_IP` to
your machine's LAN address and give a real model and speech-to-text provider.

## First deployment

Needed: an AWS account per environment, a Route 53 zone you own, and this
repository on GitHub.

1. As an administrator, once per account:
   ```
   cd infra/terraform/bootstrap
   terraform init
   terraform apply -var env=dev -var github_repository=OWNER/REPO
   ```
2. In GitHub, create an environment named `dev` with variables
   `AWS_DEPLOY_ROLE_ARN`, `TF_STATE_BUCKET` (both printed above), `DOMAIN`,
   `ALARM_EMAIL`. Add the secret `PLATFORM_CORE_TOKEN` if
   `WePrepare/Platform_Core` is private. Require approval for `prod`.
3. Run the **deploy** workflow. It tests, builds, pushes, migrates, then releases.
4. Put the real keys in Secrets Manager (`gd-dev/LLM_API_KEY`, and
   `ANTHROPIC_API_KEY` if used), then run the workflow again or force a new
   deployment. Until then the app starts but no model answers.
5. The model and its endpoint are the `llm_environment` Terraform variable. The
   default assumes an OpenAI-compatible provider for both text and speech.
6. Make the first administrator (as an ECS run-task of the api image):
   `python -m services.privacy.make_admin you@college.edu`. Administrators set
   other people's role and college with `PATCH /api/v1/admin/users/{email}`.
7. Optional synthetic room: register an account, put its password in
   `gd-dev/SYNTHETIC_PASSWORD`, and set `synthetic_email`.

## Releases and rollback

API, realtime and web release blue/green and roll back if server errors rise.
Workers roll back if tasks fail to start. Panel workers get 20 minutes to finish
their discussions before stopping. A database migration is not rolled back
automatically: keep migrations compatible with the previous release.

## Cost

This is not free to leave running: NAT gateway, two load balancers, RDS,
ElastiCache, an EC2 LiveKit node and an EC2 panel node bill by the hour. Check
the AWS pricing calculator first, and `terraform destroy` environments you are
not using.

## Verified, and not

Verified on a development machine: the backend tests (with stub models and fake
media), the migrations on SQLite, the frontend type check and build, the new
screens in a headless browser, the Compose file's syntax, both images'
dependencies resolving, and the Terraform files' syntax and cross-references.

**Not verified. Expect to fix things here on the first run:**

- `terraform validate`, `plan` or `apply` (Terraform was not available). CI runs
  `validate`.
- Building the Docker images (no Docker daemon). CI builds them.
- Any call to real AWS, Polly, LiveKit, speech-to-text or a language model.
- The panel worker in a real LiveKit room, including latency and echo.
- PostgreSQL migrations (only SQLite).
- Load: `scripts/load_test.py` for the API (raise `RATE_LIMIT_PER_MINUTE` on
  staging first, or you only measure the limiter), `lk load-test` for media.

## Not something code can finish

- Validating scores: about 30 sessions rated by placement trainers, then
  `python -m services.evaluation.validation ratings.json` on them. The one golden session in
  the repository is a synthetic example.
- A college pilot, and reviewing consent wording against the DPDP Act with
  someone qualified.
- Sending results to M16 and M17, and delivery measures: those contracts are
  not defined here. Only the M04 link exists.

## Known limits against the plan

- In rooms with AI seats, speech is transcribed when a person stops speaking,
  not streamed. Captions can trail by more than the 1 second target, and the
  end-of-turn check cannot yet read half-finished sentences (the code for it is
  in `panel_worker/hearing.py`, waiting for a streaming transcriber).
- Raise hand and typing work in AI-filled and solo rooms, not peers-only rooms.
- Accuracy, fairness (accents, mixed Hindi and English), accessibility and
  device targets in the plan have not been measured.
- Repeat scoring: `python -m services.evaluation.golden_run --reruns 5`.

## Left out on purpose

OpenTelemetry and Langfuse are not wired in; model calls are traced by the
existing `/observability` pages, services log JSON to CloudWatch and expose
`/metrics` inside the network. Managed Grafana is a switch (`grafana = true`)
without dashboards. There is no per-session cost dashboard yet.
