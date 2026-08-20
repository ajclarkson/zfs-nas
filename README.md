# zfs-nas

Rebuildable configuration and tooling for `clyde`'s NAS role: a ZFS mirror pool, three
SMB shares, nightly Backblaze B2 backups, and Prometheus metrics feeding the existing
Grafana stack managed in `cluster-ops`.

This repo captures the pieces that are safe and useful to version: install scripts,
service/timer units, the metrics exporter, and config templates. It deliberately does
**not** automate ZFS pool creation/destruction, and holds no credentials (rclone/B2
config is set up manually — see `docs/REBUILD.md`).

See `docs/DESIGN.md` for the reasoning behind every non-obvious decision (why single-bay
enclosures, why SMB not NFS, why each dataset gets the backup posture it has) and the
real bugs hit building this, and `docs/REBUILD.md` for the step-by-step rebuild sequence.

## Layout

- `scripts/install-deps.sh` — idempotent package install (zfsutils-linux, samba,
  smartmontools, hdparm, rclone, rsync)
- `docs/DESIGN.md` — decisions and why, plus gotchas worth knowing before touching a
  given part of the system again
- `docs/REBUILD.md` — full step-by-step rebuild sequence
- `smb/shares.conf.template` — the three share stanzas (`photo-archive`, `cold-storage`,
  `backups`) to merge into `/etc/samba/smb.conf`
- `udev/90-hdparm-standby-disable.rules` — per-drive APM standby disable
- `backup/zfs-b2-backup.sh` + `backup/systemd/` — snapshot-and-sync-to-B2 job, shared by
  both backup timers
- `rclone/photo-backup.filter` — RAW/DNG-only filter for the photo-archive job
  (cold-storage has no filter — backs up everything)
- `exporter/host-metrics-exporter.py` + `exporter/systemd/` — stdlib-only Prometheus
  exporter (ZFS pool/scrub state, SMART attributes, backup job status) scraped by Alloy
  in the `cluster-ops` cluster
