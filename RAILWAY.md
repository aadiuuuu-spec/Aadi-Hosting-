# Railway deployment boundary

This repository is a Docker-hosted script runner, not a Railway-native multi-tenant execution platform.

## What can run on Railway

Railway can run ordinary persistent services and attach persistent volumes. The Telegram controller process is an ordinary Python service, but this repository currently couples that controller to the Docker daemon on the same host.

## Why the current project runner cannot be deployed as-is

The project start/stop, dependency-builder, and bulk-run handlers call the local Docker CLI and require a reachable Docker daemon. Per-project writable storage additionally requires the root-owned `aadi-host-project-quota` helper and XFS/ext4 project quotas. A Railway service volume is persistent storage; it is not equivalent to a host filesystem configured with per-directory project quotas. Installing the Docker CLI in the Railway image would not provide the missing host daemon or quota administration.

Do not deploy the existing Dockerfile to Railway and advertise project execution as working. At best, the Telegram process could start while every project execution action fails.

## Required architecture for a Railway controller

A real Railway migration requires a separate execution worker on infrastructure where the operator controls the Docker daemon and filesystem quota configuration:

1. Run the Telegram bot/controller as a Railway service with a persistent volume for its state, or migrate its metadata to a managed database.
2. Run a separate worker on a dedicated Linux host/VM with Docker Engine, project quotas, the quota helper, host firewall egress rules, and stronger isolation appropriate for untrusted code.
3. Replace direct local `docker` and `sudo` subprocess calls with an authenticated, narrowly scoped worker API. The controller must never expose a Docker socket or host credentials to users or uploaded programs.
4. Authenticate worker requests, authorize every project operation against the stored owner, use idempotent job IDs, enforce timeouts and resource limits on the worker, and record job status/audit events.
5. Add integration tests against a disposable worker before enabling uploads or execution in production.

The controller exposes `/health/live` for process liveness and `/health/ready` for database, Docker-daemon and quota-helper readiness. On a Railway-only deployment, liveness can succeed while readiness correctly fails because the Docker daemon and host quota helper are absent. Until the worker API and worker-side enforcement exist, keep the complete application on a dedicated Linux VPS configured according to the setup instructions in the README. A Railway-only deployment is not a complete hosting deployment.
