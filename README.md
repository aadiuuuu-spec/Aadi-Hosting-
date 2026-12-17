# Aadi Hosting

A Telegram-based Python and JavaScript script manager.

**Owner:** [@Chocopie_paglu](https://t.me/Chocopie_paglu)  
**Updates channel:** [Join channel](https://t.me/+6yKk-KDlo1Y1ZTg5)  \n**Support group:** [Aadi X Bots](https://t.me/Aadixbots)

## MVP features

- Upload individual `.py` and `.js` files (1.5 MB maximum)
- Per-user file ownership checks and a three-file limit
- Start, stop, view recent logs, and delete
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
