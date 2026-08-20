# Rebuilding clyde's NAS role from scratch

This is the concise step-by-step version. For the full history, rationale, and bugs hit
along the way, see `PLAN.md` in the `zfs-nfs` working directory (not this repo) —
that's the design log this repo's "final state" was extracted from.

**Nothing in this repo creates or destroys the ZFS pool.** That step is manual and
deliberately not scripted — see step 2.

## 1. Install dependencies

```
sudo scripts/install-deps.sh
```

Installs zfsutils-linux (+ DKMS build against current kernel headers — requires the
`contrib` apt component), samba, smartmontools, hdparm, rclone, rsync.

## 2. Import or create the ZFS pool (manual — not scripted)

If the drives already have the pool on them (e.g. replacing the boot drive/OS, not the
data drives):
```
sudo zpool import tank
```

If building fresh on new/blank drives — **destructive, double-check drive identifiers
first** (`ls -la /dev/disk/by-id/`, confirm against known serials):
```
sudo zpool create tank mirror /dev/disk/by-id/<drive-1> /dev/disk/by-id/<drive-2>
sudo zfs create tank/shares
sudo zfs create tank/shares/photo-archive
sudo zfs create tank/shares/cold-storage
sudo zfs create tank/shares/backups
```
`compression=lz4` and `atime=off` are set at the `tank` level and inherit down —
no per-dataset options needed for these three.

Verify: `zpool status tank`, `zfs list -r tank`.

## 3. Samba shares

Merge `smb/shares.conf.template` into `/etc/samba/smb.conf` (paste the three share
stanzas in before `[printers]`, matching the original layout). Then:
```
sudo testparm -s
sudo systemctl reload smbd
```
Users authenticate via their existing Samba account (`smbpasswd -a <user>` if the
account doesn't already have one) — `valid users = ajclarkson` on each share.

## 4. Drive standby / spin-down

Copy `udev/90-hdparm-standby-disable.rules` to `/etc/udev/rules.d/`, then:
```
sudo udevadm control --reload-rules
sudo udevadm trigger
```
This disables APM standby (`hdparm -B 254 -S 0`) per-drive by serial — update the
`ID_SERIAL_SHORT` values in the file if the physical drives change.

## 5. rclone remotes (credentials — set up manually, never stored here)

```
rclone config
```
Add two B2 remotes matching what `backup/systemd/*.service` expect:
- `ajclarkson-photo-archive-backblaze` → bucket `ajclarkson-photo-archive`
- `ajclarkson-cold-storage-backblaze` → bucket `ajclarkson-cold-storage`

Both buckets: SSE-B2 server-side encryption enabled, "keep prior versions" lifecycle
rule (see PLAN.md for the exact retention reasoning). Config lives at
`~/.config/rclone/rclone.conf` — this file (with credentials) is **not** part of this
repo and needs recreating by hand.

## 6. Backup jobs

```
sudo install -m 755 backup/zfs-b2-backup.sh /usr/local/sbin/zfs-b2-backup.sh
sudo install -m 644 backup/systemd/*.service backup/systemd/*.timer /etc/systemd/system/
sudo install -m 644 rclone/photo-backup.filter /etc/rclone/photo-backup.filter
sudo systemctl daemon-reload
sudo systemctl enable --now photo-backup.timer cold-backup.timer
```

Test each job manually before trusting the timer:
```
sudo systemctl start photo-backup.service && journalctl -u photo-backup.service -n 20
sudo systemctl start cold-backup.service && journalctl -u cold-backup.service -n 20
cat /var/lib/photo-backup/status.json /var/lib/cold-backup/status.json
```

`backups` share (Arq destination) has no backup job of its own — it's the destination,
not a source.

## 7. Metrics exporter

```
sudo install -m 755 exporter/host-metrics-exporter.py /usr/local/sbin/host-metrics-exporter.py
sudo install -m 644 exporter/systemd/host-metrics-exporter.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now host-metrics-exporter.service
curl -s localhost:9101/metrics | head -20
```

Then confirm the `cluster-ops` repo still has the `prometheus.scrape` block targeting
`10.0.0.54:9101` in `apps/k8s-monitoring.yaml`, and the `storage-health` dashboard +
`ZFSPoolNotOnline`/`BackupStale` alerts in `terraform/grafana/` — those are managed in
that repo, not this one, and should already be live if the cluster itself wasn't rebuilt.

## 8. Arq (Mac side, not on clyde)

Point Arq at `smb://clyde/backups`. `~/Library` excluded from the source set. See
PLAN.md for the full reasoning on scope and retention.
