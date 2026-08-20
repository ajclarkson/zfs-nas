#!/bin/bash
# Installs all packages needed for clyde's NAS role. Idempotent — safe to re-run.
# Does NOT touch ZFS pool state, samba config, or any application config —
# see docs/REBUILD.md for the full sequence this fits into.
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Run as root (sudo $0)" >&2
  exit 1
fi

echo "==> apt update"
apt-get update

echo "==> Installing kernel headers for DKMS (must match running kernel)"
apt-get install -y "linux-headers-$(uname -r)"

echo "==> Installing ZFS (contrib repo required on Debian)"
if ! grep -rq contrib /etc/apt/sources.list /etc/apt/sources.list.d/ 2>/dev/null; then
  echo "WARNING: 'contrib' component not found in apt sources — zfsutils-linux install will" >&2
  echo "likely fail. Add 'contrib' to your Debian sources before re-running." >&2
fi
DEBIAN_FRONTEND=noninteractive apt-get install -y zfsutils-linux
dkms autoinstall

echo "==> Installing Samba (SMB shares)"
apt-get install -y samba

echo "==> Installing SMART monitoring and drive power management tools"
apt-get install -y smartmontools hdparm

echo "==> Installing rclone (not packaged in apt at a current-enough version — official installer)"
if ! command -v rclone >/dev/null; then
  curl -fsSL https://rclone.org/install.sh | bash
else
  echo "rclone already installed ($(rclone version | head -1)), skipping"
fi

echo "==> Installing rsync (needed for one-off imports over SSH)"
apt-get install -y rsync

echo
echo "Dependencies installed. Next: see docs/REBUILD.md for pool import/create,"
echo "share config, udev rules, backup jobs, and the metrics exporter."
