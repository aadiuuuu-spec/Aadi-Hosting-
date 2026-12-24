# Aadi Hosting

A Telegram-based Python and JavaScript script manager.

**Owner:** [@Chocopie_paglu](https://t.me/Chocopie_paglu)  
**Updates channel:** [Join channel](https://t.me/+6yKk-KDlo1Y1ZTg5)  
**Support group:** [Aadi X Bots](https://t.me/Aadixbots)

## MVP features

- Upload individual `.py` / `.js` files or bounded ZIP projects (20 MB upload maximum; 10 MB extracted)
- Per-user file ownership checks and a three-file limit
- Start, stop, restart, view recent logs, and delete
- CPU, memory, process-count, read-only filesystem, and no-network restrictions for each script
- SQLite metadata storage
- Bot token and admin ID supplied through environment variables

ZIP uploads, dependency installation, billing, subscriptions, broadcasts, and web dashboards are not included in this first version.

## Requirements

- A Linux VPS with Docker Engine installed and running
- Python 3.12+
- A Telegram bot token
- Your numeric Telegram user ID

Do not deploy this workload on Vercel: persistent Docker workloads need a VPS or dedicated server.

## Setup

1. Clone this repository.
2. Create a virtual environment and install dependencies:

   `python -m venv .venv`  
   `source .venv/bin/activate`  
   `pip install -r requirements.txt`

3. Copy `.env.example` to `.env` and fill in `BOT_TOKEN` and `ADMIN_ID`.
4. Export the variables (or load them with your process manager):

   `export BOT_TOKEN="your-token"`  
   `export ADMIN_ID="your-numeric-telegram-id"`

5. Start the bot:

   `python bot.py`

### Run continuously with systemd

1. Copy the repository to `/opt/aadi-hosting`.
2. Create a dedicated Linux service account and grant it Docker access. **Membership in the Docker group is effectively root-level access.** Use a dedicated VPS and do not grant this account access to unrelated sensitive files.
3. Copy `deploy/aadi-hosting.service` to `/etc/systemd/system/aadi-hosting.service`.
4. Create `/etc/aadi-hosting.env` with `BOT_TOKEN`, `ADMIN_ID`, and `DATA_DIR=/opt/aadi-hosting/data`. Set permissions to `600` and ownership to the service account.
5. Create the data directory and give it to the service account.
6. Create the virtual environment in `/opt/aadi-hosting/.venv`, install requirements, then run `sudo systemctl daemon-reload && sudo systemctl enable --now aadi-hosting`.
7. Check status and logs with `sudo systemctl status aadi-hosting` and `sudo journalctl -u aadi-hosting -f`.

Do not put real bot tokens in GitHub, README files, screenshots, or chat messages.

The account running the bot must have permission to access the Docker daemon. **Docker daemon access is effectively host-admin access**; run this controller only on a dedicated VPS you control, never on a shared machine.

## Runtime security notes

Uploaded programs are untrusted. The MVP runs them in separate Docker containers with networking disabled, resource limits, a read-only root filesystem, a non-root UID, dropped Linux capabilities, and no-new-privileges. The bot controller itself is trusted and must be protected.

This is a baseline, not a perfect sandbox. For public multi-user hosting, use a separate worker host/VM, stronger isolation (for example, microVMs), disk quotas, audit logs, rate limits, and operational monitoring. Do not expose Docker socket access to uploaded workloads.

## Current limitations

- Only standalone Python and JavaScript files are accepted.
- No third-party package installation is provided.
- No persistent writable user storage is mounted into workloads.
- Container images must be available to Docker on first launch.
- This MVP is not production-ready for untrusted public traffic.


## Owner review and account controls

New uploads are stored as pending requests and are **not executable until the owner approves them**. The owner receives Approve/Reject buttons; decisions are tied to short opaque request IDs rather than project names. Pending requests survive bot restarts.

Available user commands:
- `/start`, `/help` — welcome and help
- `/files`, `/checkfiles` — list approved projects
- `/uploadfile` — upload instructions
- `/myinfo` — account and quota details
- `/subscriptions` — current plan and expiry
- `/status`, `/ping`, `/botspeed` — service checks
- `/statistics` — public project statistics
- `/updateschannel`, `/contactowner` — support links

Owner-only commands:
- `/adminpanel`, `/pending`, `/usermanagement` — review queue and account overview
- `/addadmin USER_ID`, `/removeadmin USER_ID`, `/admins` — manage admin roles
- `/ban USER_ID`, `/unban USER_ID` — account restrictions
- `/setlimit USER_ID COUNT` (alias: `/allow`) — custom project quota
- `/addsubscription USER_ID DAYS`, `/removesubscription USER_ID`, `/checksubscription USER_ID`
- `/lockbot`, `/unlockbot` — pause/resume new uploads
- `/channeladd @channel [invite_link]`, `/channelremove CHANNEL`, `/channels` — force-join configuration
- `/runallcode`, `/stopall` — owner-only bulk container controls
- Reply to a message with `/broadcast` — copy it to known users

The default quota is three projects; an active owner-granted subscription allows five unless a custom quota is set. The owner account is exempt from the upload quota.

## Deliberately not enabled yet

The uploaded archive also contains ZIP uploads, automatic dependency installation, and host-process execution. Those are **not copied** into this build: its original implementation runs user code on the bot host and installs packages into host-managed environments, which is not an acceptable public-hosting isolation boundary. ZIP uploads are enabled with path-traversal, symlink, file-count, per-file-size, total-unpacked-size, and compression-ratio checks. Each extracted project is mounted read-only into its own restricted Docker container. Dependency installation and `/manualinstall` remain disabled until a controlled image-build worker is added. The archive's broad host-process launch and unrestricted package installation are intentionally not reproduced. The current runner remains Docker-based, with network disabled and resource limits. Do not treat regex scanning or approval as a sandbox.
