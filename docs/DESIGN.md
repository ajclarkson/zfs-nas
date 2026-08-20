# Design decisions

Why things are built the way they are. Each section is a decision + the reasoning behind
it; `Gotcha:` notes call out non-obvious bugs hit along the way that are worth knowing if
you're touching that part of the system again.

## Hardware: single-bay USB enclosures only

Cheap dual-bay "dumb" JBOD enclosures share bridge/hub/power circuitry across both drive
bays. Under concurrent multi-drive I/O — which a ZFS mirror hits constantly, on every
write and every scrub/resilver — combined throughput on one tested enclosure collapsed to
~16MB/s (vs. ~390MB/s expected), even after fixing an unrelated UAS firmware timeout bug
and a USB3 LPM reset issue on the same hardware. Individual-drive and concurrent-*read*
performance were both fine, isolating the fault to the enclosure's shared write path, not
the drives or bridge chipset. Switched to two independent single-bay enclosures (separate
bridge, PSU, and USB port each) — structurally eliminates the contention.

Always reference drives via `/dev/disk/by-id/...`, never `/dev/sdX` — device letters
shift across reboots and enumeration order.

## ZFS pool

- `ashift=12` set explicitly at pool creation, never left to auto-detection — a USB
  bridge can misreport sector geometry, and getting this wrong silently and permanently
  kills write performance with no fix short of rebuilding the pool.
- `compression=lz4` and `atime=off` set once at the `tank` level, inherited by every
  child dataset.
- `tank/shares` exists as a parent purely so shared defaults are set once and future
  shared datasets inherit them automatically — it's never shared itself.
- Scrub: Debian's `zfsutils-linux` ships a disabled systemd timer template for this
  already (`zfs-scrub-monthly@.timer`) — enabled rather than hand-rolling a cron job.
- Deliberately skipped: deduplication (RAM cost rarely worth it), SLOG/L2ARC (no
  bottleneck that would justify it at this scale).

## Protocol: SMB only, not NFS

The actual clients are Mac and iOS. iOS/iPadOS Files app doesn't support NFS at all, and
macOS treats SMB as its default network protocol with simpler username/password auth —
NFS's UID/GID-matching trust model is unnecessary friction for a personal multi-device
setup. `sharenfs`/`sharesmb` are independent per-dataset properties, so nothing prevents
adding NFS later per-dataset if a Linux client ever needs it.

## Three datasets, three backup postures

| Dataset | Share | B2 backup | Filter |
|---|---|---|---|
| `photo-archive` | `[photo-archive]` | yes | RAW/DNG only |
| `cold-storage` | `[cold-storage]` | yes | none (everything) |
| `backups` | `[backups]` (Arq destination) | no | n/a |

**photo-archive filter logic** — RAW and DNG go to B2 (irreplaceable originals and
edit-history-carrying exports respectively); JPEG doesn't (regenerable from RAW/DNG, and
already independently protected via Apple Photos/iCloud). Since `raw`/`dng` folders
repeat at arbitrary depth (`<year>/<location>/<shoot>/raw/...`), the filter matches by
directory name at any depth rather than a fixed path:
```
- /_incoming/**
+ /**/raw/**
+ /**/RAW/**
+ /**/dng/**
+ /**/DNG/**
- **
```
`_incoming/` is trip-time staging (see "Travelling workflow" below) — disposable, never
part of the organized archive, excluded even though its contents may also contain
`raw/`/`dng/` subfolders.

`Gotcha:` rclone filters are first-match-wins, evaluated top to bottom. The exclude for
`_incoming/` must come *before* the raw/dng includes — otherwise `+ /**/raw/**` matches a
file inside `_incoming/` before the exclude rule is ever reached, silently including
staging content that should have been skipped. Caught via dry-run against a synthetic
test tree, not assumed.

`Gotcha:` rclone filter matching is case-sensitive. Real on-disk folders turned out to be
uppercase (`RAW`/`DNG`), not lowercase as first assumed — every real photo would have
been silently excluded. Caught by reading actual sync output during a real import, not by
testing against synthetic data alone. Lesson: always verify a filter against real data,
not just a hand-built test case — a filter can be internally logical and still wrong
about what the real directory structure actually looks like.

**cold-storage** — no filter, backs up the whole dataset. Distinct from `backups`
(below): this is for things worth keeping but not needed on the Mac day-to-day, not a
live client-driven backup destination.

**backups (Arq destination)** — deliberately has no B2 leg. This share only holds Arq
backups of content that's already independently redundant (iCloud-synced folders,
git-tracked repos, low-value local app config) — its whole purpose is protection against
MacBook drive loss, not being the only copy of anything. Adding B2 here would be backing
up a backup of things that are themselves already backed up elsewhere. Arq's own
destination-side versioning already covers "recover an old version," independent of
what's underneath it. Named generically (not `arq` or `mac-backup`) so it can host other
local backup clients later without implying it's Arq-specific.

## Backup mechanism: snapshot, then rclone sync

Both B2-backed jobs run through a single shared script
(`backup/zfs-b2-backup.sh <job> <dataset> <remote> <status-file> [filter]`) rather than
duplicating the logic per job — the snapshot/sync/status/cleanup sequence has already had
two real bugs found and fixed in it (below), and duplicating it would duplicate the risk
of reintroducing them.

Sequence: snapshot the dataset immediately before syncing, point `rclone sync` at the
snapshot's `.zfs/snapshot/<name>/` path (not the live dataset) so a mid-write read can
never produce an inconsistent backup, then destroy the snapshot via a
`trap cleanup EXIT TERM INT`.

`Gotcha:` the trap originally only caught `EXIT`. Stopping the systemd service sent
SIGTERM to the whole cgroup, and bash was killed by the signal's default disposition
before the EXIT trap got a chance to run — left a stale snapshot behind. Fixed by
explicitly trapping `TERM`/`INT` too; verified by triggering and stopping the service
again and confirming a clean exit with nothing left behind. Relying on "EXIT trap alone
covers signals" is not safe in bash.

`Gotcha:` a real scheduled run failed with `line N: success: unbound variable` under
`set -euo pipefail`, despite the underlying rclone sync having fully succeeded (verified
against B2's object count). The exact mechanism didn't reliably reproduce in isolated
repros of the same `&&`-chained assignment pattern. Rather than keep chasing the precise
quirk, rewrote the status-writing logic to use explicit `if`/`else` throughout instead of
relying on `&&` short-circuit chains for control flow — sidesteps the whole class of bug
regardless of root cause. General lesson: `&&`-chained assignments under `set -e` are
fragile in ways that don't always reproduce predictably outside their exact original
context; prefer explicit `if`/`else` for anything status/control-flow related.

`hard_delete=false` (rclone B2 remote default) is kept — `rclone sync` deletions hide
files rather than permanently destroying them, working together with B2 bucket
versioning as the safety net against propagating an accidental local deletion into
permanent data loss.

## B2 bucket lifecycle: keep prior versions for 90 days

Pairs with `hard_delete=false` above. 90 days is enough time to notice something's
missing during normal use, without being unbounded. Deliberately not "keep all versions
forever" — that would also apply to every DNG re-export from the considered-edit workflow
(a normal, frequent, expected overwrite of the same filename, not a mistake), so
"forever" would mean paying to store every historical edit iteration of every photo
indefinitely.

## B2 key scoping

`Gotcha:` a write-only-capability key (reasoning: `rclone sync` only needs to compare
hashes to decide what to upload, never needs to read existing content) turned out to also
exclude `listFiles` — and `rclone sync` needs to list the destination to do that
comparison at all. Result: `401 unauthorized` reading the destination root. The
`readFiles` assumption was correct; the omission that broke it was `listFiles`. Minimum
capability set for `rclone sync` to work: `listBuckets` + `listFiles` + `writeFiles` +
`deleteFiles` — omit only `readFiles` if trying to scope a key narrowly. B2's web console
presets (Read Only / Write Only / Read and Write) may not offer that exact granularity;
the B2 CLI's custom capability list does.

## Encryption: B2 server-side only, no client-side crypt

B2's SSE-B2 (server-side encryption, Backblaze-managed keys) is enabled on both buckets —
free, no workflow impact, applies to new writes going forward (doesn't retroactively
touch existing objects, but the nightly resync naturally re-covers anything that
changes). Deliberately not layering an rclone `crypt` remote on top: real complexity
(an unrecoverable-if-lost password) for a benefit — protecting against B2 itself or a
compromised B2 account seeing plaintext — that wasn't judged worth trading away
B2-console browsability and simplicity for.

## Drive standby

First real SMB access caused an audible full drive spin-up — bad for a server hit by
both interactive browsing and scheduled backup jobs. Fixed via `hdparm -B 254 -S 0`
(max-performance APM level, standby timer disabled entirely) on both drives, made
persistent via a udev rule keyed to each drive's serial (`ID_SERIAL_SHORT`), not device
letter, so it reapplies on every boot/replug regardless of enumeration order.

`Gotcha:` `hdparm -C` (power state check) returns "unknown" through a USB bridge — a
common limitation, not itself a sign anything's wrong. The actual fix target was the
ATA standby timer, independent of the APM level readback.

## Monitoring: standalone exporter, not node-exporter's textfile collector

The cluster's `k8s-monitoring` Helm chart only exposes `telemetryServices.node-exporter`
as a bare on/off toggle — no `extraArgs`/hostPath passthrough to configure
`--collector.textfile.directory`. Patching the rendered DaemonSet via `postRenderers` was
possible but unnecessary: the cluster-ops repo already has an established pattern for
this exact situation (a standalone exporter scraped by fixed host:port, same as its
existing `zigbee2mqtt_exporter`), which fits without touching the chart at all.

Metrics are labeled by job (`backup_last_success_timestamp_seconds{job="photo-archive"}`)
rather than one metric name per backup job — lets a single Grafana alert rule cover every
current and future backup job automatically (Grafana fires one alert instance per label
value), instead of needing a new rule added by hand each time a job is added.

`Gotcha:` `zpool status -j`'s scrub `end_time` comes formatted as
`"Wed 19 Aug 14:28:20 BST 2026"` (day-name, day-number, month) — GNU `date -d` silently
fails to parse that field order, only working once day-number and month are swapped to
ctime order (`"Wed Aug 19 ..."`). Caught by actually checking the metrics output, not
assuming the parse worked.

`Gotcha:` Grafana's `dateTimeFromNow` field unit expects milliseconds since epoch;
Prometheus timestamps are seconds by convention. Without multiplying by 1000 in the panel
query, timestamps displayed as "57 years ago" (landing near the Unix epoch instead of the
real time).

## Travelling workflow: `_incoming/` as disposable staging, not a live sync target

The problem being avoided: treating the tank as a live mirror of an actively-evolving
mobile edit session, which turns into an open-ended reconciliation problem if trip-time
culls/edits keep changing after already pushing to the tank.

The fix: separate "loss protection while travelling" (doesn't need to be organized or
final, just needs to exist somewhere other than the bag with the camera/iPad/SSD) from
"the canonical archive" (one clean, deliberate import, done once, when the trip's
cull/edit process has settled). Trip-time pushes go to `_incoming/<trip>/` — excluded
from the B2 backup filter (above) and from the organized archive structure — so every
push during the trip is just insurance, safe to overwrite/re-push/ignore. The one real
import into the proper `<year>/<location>/<shoot>/raw|dng` structure happens once, at
home, after which `_incoming/<trip>/` is just cleared out with no per-file reconciliation
needed.

## Longhorn's own B2 backup: left as-is, not routed through this pool

Longhorn (a separate, pre-existing system on the k3s cluster) already backs up directly
to its own B2 bucket via its native S3-compatible target. Considered adding a local NFS
leg on this pool, either in parallel or chained (`Longhorn → NFS → rclone → B2`).
Rejected: direct Longhorn → B2 already provides genuine offsite protection via
Longhorn's own tested restore path, no restore-speed problem has actually been hit to
justify the added complexity, and the *chained* shape would specifically be worse than
the status quo — replacing a native, tested S3 restore path with a bespoke "reconstruct a
backup-target tree from a raw file dump" process, more fragile exactly in the disaster
scenario where that matters most. If restore speed ever becomes a real problem, the
better fix is Longhorn writing to NFS and B2 as two independent parallel targets, not
chained — revisit then, not preemptively.

## Deliberately not done

- **Local ZFS snapshot retention** (a longer-retained local snapshot schedule for fast
  local recovery, distinct from the transient per-backup-run snapshots above) — relying
  on B2's 90-day version history as the recovery mechanism instead. Slower to restore
  from than a local `zfs rollback`, but already in place and sufficient for current risk
  tolerance. If revisited: snapshot storage cost is proportional to data *churn*, not
  dataset size, so check real cost via `zfs list -o name,used,usedbysnapshots,refer`
  rather than estimating blindly.
- **Static SMART pending-sector threshold alert** — the dashboard's trend panel covers
  "watch growth, not the current count" for now; a static cutoff needs more thought on
  calibration before it's worth alerting on.
- **Pushing `_incoming/` directly to B2 during travel** (e.g. via an iOS-compatible B2
  client, as an alternative to routing everything through the home VPN) — not resolved,
  current approach is SMB-over-VPN only.
