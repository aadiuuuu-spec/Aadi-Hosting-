#!/usr/bin/env bash
set -euo pipefail
if [[ "$EUID" -ne 0 ]]; then echo "Run with sudo: sudo $0 [DATA_DIR] [SERVICE_USER]" >&2; exit 1; fi
DATA_DIR="${1:-/opt/aadi-hosting/data}"
SERVICE_USER="${2:-${SUDO_USER:-aadi-hosting}}"
[[ "$DATA_DIR" == /* ]] || { echo "DATA_DIR must be an absolute path." >&2; exit 1; }
id "$SERVICE_USER" >/dev/null 2>&1 || { echo "Service user '$SERVICE_USER' does not exist." >&2; exit 1; }
PROJECT_DATA_DIR="$(realpath -m "$DATA_DIR/project_data")"
install -d -o "$SERVICE_USER" -g "$(id -gn "$SERVICE_USER")" -m 0700 "$PROJECT_DATA_DIR"
install -d -m 0755 /usr/local/sbin /etc/sudoers.d
cat > /etc/aadi-hosting-project-quota.conf <<EOF
PROJECT_DATA_DIR="$PROJECT_DATA_DIR"
QUOTA_SIZE_MB="128"
QUOTA_INODES="20000"
EOF
chmod 0600 /etc/aadi-hosting-project-quota.conf
install -m 0755 "$(dirname "$0")/aadi-host-project-quota" /usr/local/sbin/aadi-host-project-quota
printf '%s ALL=(root) NOPASSWD: /usr/local/sbin/aadi-host-project-quota\n' "$SERVICE_USER" > /etc/sudoers.d/aadi-host-project-quota
chmod 0440 /etc/sudoers.d/aadi-host-project-quota
visudo -cf /etc/sudoers.d/aadi-host-project-quota
echo "Installed 128 MiB / 20,000-inode per-project quotas for $PROJECT_DATA_DIR."
echo "Enable project quotas on the underlying XFS/ext4 filesystem before starting projects."
