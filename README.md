# Aadi Hosting

A Telegram-based Python and JavaScript script manager.

**Owner:** [@Chocopie_paglu](https://t.me/Chocopie_paglu)  
**Updates channel:** [Join channel](https://t.me/+6yKk-KDlo1Y1ZTg5)  
**Support group:** [Aadi X Bots](https://t.me/Aadixbots)

## MVP features

- Upload individual `.py` / `.js` files or bounded ZIP projects (20 MB upload maximum; 10 MB extracted)
- Per-user file ownership checks and a five-project default limit
- Start, stop, restart, view recent logs, and delete
- ZIP project support with bounded extraction and nested entry points
- Owner-approved Python and Node.js dependency builds
- CPU, memory, process-count, read-only source, hard-quota persistent `/data` storage for each script; network mode is operator-configurable
- SQLite metadata storage
- Bot token and admin ID supplied through environment variables

Billing and web dashboards are not included in this version. Subscription and owner-management commands are available in Telegram.

## Requirements

- A Linux VPS with Docker Engine installed and running
- Python 3.12+
- A Telegram bot token
- Your numeric Telegram user ID

Do not deploy this workload on Vercel: persistent Docker workloads need a VPS or dedicated server. See [RAILWAY.md](RAILWAY.md) for the Railway-specific architecture boundary and the separate-worker design required before a Railway migration.

## Setup

1. Clone this repository.
2. Create a virtual environment and install dependencies:

   `python -m venv .venv`  
   `source .venv/bin/activate`  
   `pip install -r requirements.txt`

3. Copy `.env.example` to `.env` and fill in `BOT_TOKEN` and `ADMIN_ID`. Set `SUPPORT_GROUP_ID` and `SUPPORT_GROUP_URL` to the required support group; the bot must be able to verify membership there. Add extra force-join channels with `/channeladd`.
4. Export the variables (or load them with your process manager):

   `export BOT_TOKEN="your-token"`  
   `export ADMIN_ID="your-numeric-telegram-id"`

5. Start the bot:

   `python bot.py`

### Run continuously with systemd

1. Copy the repository to `/opt/aadi-hosting`.
2. Create a dedicated Linux service account and grant it Docker access. **Membership in the Docker group is effectively root-level access.** Use a dedicated VPS and do not grant this account access to unrelated sensitive files.
3. Enable filesystem project quotas on the filesystem containing `/opt/aadi-hosting/data` (XFS: mount with `prjquota`; ext4: enable the `project` feature and mount with `prjquota`). The quota helper supports only XFS and ext4 with project quotas enabled. For ext4, enable the `project` and `quota` filesystem features with `tune2fs -O project,quota /dev/DEVICE` during a maintenance window, then add `prjquota` to the filesystem's mount options. For XFS, add `prjquota` to the mount options.
4. Install the narrowly scoped root helper: `sudo bash deploy/install-project-quota.sh /opt/aadi-hosting/data aadi-hosting`. It configures a 128 MiB and 20,000-inode hard limit per project and grants only the helper command through sudoers.
5. Copy `deploy/aadi-hosting.service` to `/etc/systemd/system/aadi-hosting.service`.
6. Create `/etc/aadi-hosting.env` with `BOT_TOKEN`, `ADMIN_ID`, and `DATA_DIR=/opt/aadi-hosting/data`. Set permissions to `600` and ownership to the service account.
7. Create the data directory and give it to the service account.
8. Create the virtual environment in `/opt/aadi-hosting/.venv`, install requirements, then run `sudo systemctl daemon-reload && sudo systemctl enable --now aadi-hosting`.
9. Check status and logs with `sudo systemctl status aadi-hosting` and `sudo journalctl -u aadi-hosting -f`.

Do not put real bot tokens in GitHub, README files, screenshots, or chat messages.

The account running the bot must have permission to access the Docker daemon. **Docker daemon access is effectively host-admin access**; run this controller only on a dedicated VPS you control, never on a shared machine.

## Runtime security notes

Uploaded programs and package build scripts are untrusted. Runtime containers use resource limits, a read-only root filesystem, a non-root UID, dropped Linux capabilities, and no-new-privileges. Their network is configurable with `HOSTING_NETWORK` (default `bridge`) so hosted bots can call Telegram and external APIs. The bot controller itself is trusted and must be protected.

This is a baseline, not a perfect sandbox. For public multi-user hosting, run the controller and build worker on a dedicated worker host/VM, use stronger isolation (for example, microVMs), audit logs, rate limits, and operational monitoring. Apply host firewall egress rules to block loopback, private/LAN, link-local, and cloud-metadata destinations while allowing only required public services. Docker bridge networking alone is not an egress security policy. Do not expose Docker socket access, bot tokens, or controller files to uploaded workloads.

## Health endpoints

- `GET /health/live` confirms the controller process and HTTP health server are alive.
- `GET /health/ready` checks SQLite, Docker CLI/daemon, and the project quota helper. It returns HTTP 503 when project execution is not ready; a Railway liveness check must not be mistaken for execution readiness.

## Current limitations

- Python and JavaScript entry points are supported; ZIP projects can include local modules and assets.
- Each project has a persistent writable `/data` directory with a hard 128 MiB and 20,000-inode filesystem project quota. Project startup fails closed if quota enforcement is not configured or supported.
- Build and runtime images are downloaded on first use.
- Dependency builds require outbound network access to package registries. When a project has no manifest, the host statically scans Python imports or JavaScript `require`/`import` statements, writes a manifest, and builds detected third-party packages in the isolated dependency builder. Static detection is best-effort; dynamic imports still require a manifest or `/manualinstall`.
- This MVP is not production-ready for untrusted public traffic. The quota installer requires root and a filesystem mounted with project quota support.


## Owner review and account controls

New uploads are stored as pending requests and are **not executable until the owner approves them**. The owner receives Approve/Reject buttons; decisions are tied to short opaque request IDs rather than project names. Pending requests survive bot restarts.

Available user commands:
- `/start`, `/help` — welcome and help
- `/files`, `/checkfiles` — list approved projects
- `/uploadfile` — upload instructions
- `/renameproject PROJECT_ID NEW_NAME` — rename an approved project
- Project controls include a main-file selector for ZIP projects with multiple Python/JavaScript entry points
- `/myinfo` — account and quota details
- `/subscriptions` — current plan and expiry
- `/status`, `/ping`, `/botspeed` — service checks
- `/statistics` — public project statistics
- `/updateschannel`, `/contactowner` — support links
- `/manualinstall PROJECT_ID [package1 package2 ...]` (alias: `/install`) — request owner-approved dependencies from a manifest or named packages

Owner-only commands:
- `/adminpanel`, `/pending`, `/usermanagement` — review queue and account overview
- `/addadmin USER_ID`, `/removeadmin USER_ID`, `/admins` — manage admin roles
- `/ban USER_ID`, `/unban USER_ID` — account restrictions
- `/setlimit USER_ID COUNT` (alias: `/allow`), `/resetlimit USER_ID` — set or clear a custom project quota
- `/user USER_ID` — inspect a user's account, limits, subscription, and project count
- `/userprojects USER_ID` — list and manage a user's projects
- `/addsubscription USER_ID DAYS`, `/removesubscription USER_ID`, `/checksubscription USER_ID`
- `/lockbot`, `/unlockbot` — pause/resume new uploads
- `/channeladd @channel [invite_link]`, `/channelremove CHANNEL`, `/channels` — force-join configuration
- `/runallcode`, `/stopall` — owner-only bulk container controls
- Reply to a message with `/broadcast` — preview and explicitly confirm/cancel before copying it to registered users

The default quota is five projects; an active owner-granted subscription also allows five unless a custom quota is set. The owner account is exempt from the upload quota.

## Dependency installation workflow

When the owner approves an upload, the bot automatically detects `requirements.txt` / `pyproject.toml` for Python or `package.json` for Node.js and installs declared dependencies. No `/manualinstall` command is needed for those manifests. If no manifest exists, users can still run `/manualinstall PROJECT_ID package1 package2` to request packages; the owner must approve that request.

- Python: `requirements.txt` or `pyproject.toml`, plus explicitly requested package specs.
- Node.js: `package.json` and optional `package-lock.json`, plus explicitly requested packages.
- At most 20 manually named packages per request.
- Builds have a 10-minute timeout, 512 MB memory limit, 1 CPU, 128 process limit, and 200 MB installed-dependency cap.
- Project source is mounted read-only; only a fresh staging dependency directory is writable. Runtime data is written separately under `/data`, capped at 128 MiB and 20,000 inodes per project by filesystem project quotas.
- Build containers are disposable, run as non-root, drop capabilities, and receive no bot token, application secrets, or Docker socket.
- On success, the staged dependencies are attached read-only to the project's runtime container. Restart the project to load them.
- Each runtime gets a project-specific persistent `/data` mount for SQLite databases, sessions, downloads, and other writable application data. Source remains read-only.

Package build scripts execute third-party code. The builder has outbound access to package registries, so deploy it on a dedicated worker and enforce host-level egress filtering before accepting public users. These controls reduce exposure but do not make arbitrary package builds risk-free.

## Deliberate security boundary

The uploaded archive's broad host-process execution and unrestricted host package installation are not used. User programs and dependency builds run only inside restricted Docker containers. Approval is an administrative gate, not a sandbox. This project is still an MVP and needs a dedicated worker, egress firewalling, and stronger isolation before being exposed as a public multi-tenant hosting service.
