#!/usr/bin/env python3
"""Prometheus exporter for ZFS pool health, SMART attributes, and backup jobs —
scraped directly by Alloy at a fixed host:port, same pattern as the other
standalone exporters already scraped by alloy-metrics.
"""
import json
import subprocess
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

POOL = "tank"
DRIVES = {
    "ZDHAY4G6": "/dev/disk/by-id/ata-ST4000VN008-2DR166_ZDHAY4G6",
    "ZDHAY6Q0": "/dev/disk/by-id/ata-ST4000VN008-2DR166_ZDHAY6Q0",
}
BACKUP_STATUS_FILES = {
    "photo-archive": "/var/lib/photo-backup/status.json",
    "cold-storage": "/var/lib/cold-backup/status.json",
}
LISTEN_PORT = 9101

SMART_ATTR_IDS = {
    5: "reallocated_sector_count",
    197: "current_pending_sector",
    198: "offline_uncorrectable",
}


def run_json(cmd):
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        return json.loads(out.stdout)
    except Exception:
        return None


def parse_date_to_epoch(datestr):
    # zpool -j gives e.g. "Wed 19 Aug 14:28:20 BST 2026" (day-num before month);
    # GNU date -d wants ctime order (month before day-num) to parse it.
    parts = datestr.split()
    if len(parts) >= 3 and parts[1].isdigit() and parts[2].isalpha():
        parts[1], parts[2] = parts[2], parts[1]
    datestr = " ".join(parts)
    try:
        out = subprocess.run(["date", "-d", datestr, "+%s"], capture_output=True, text=True, timeout=5)
        return int(out.stdout.strip())
    except Exception:
        return None


def collect_capacity_metrics(lines):
    try:
        out = subprocess.run(
            ["zpool", "list", "-Hp", "-o", "name,size,alloc,free,capacity", POOL],
            capture_output=True, text=True, timeout=15,
        )
        name, size, alloc, free, cap = out.stdout.strip().split("\t")
        lines.append(f'zfs_pool_size_bytes{{pool="{POOL}"}} {size}')
        lines.append(f'zfs_pool_alloc_bytes{{pool="{POOL}"}} {alloc}')
        lines.append(f'zfs_pool_free_bytes{{pool="{POOL}"}} {free}')
        lines.append(f'zfs_pool_capacity_percent{{pool="{POOL}"}} {cap}')
    except Exception:
        pass


def collect_zfs_metrics(lines):
    data = run_json(["zpool", "status", "-j", POOL])
    if not data:
        lines.append(f'zfs_pool_up{{pool="{POOL}"}} 0')
        return
    lines.append(f'zfs_pool_up{{pool="{POOL}"}} 1')
    collect_capacity_metrics(lines)

    pool = data.get("pools", {}).get(POOL, {})
    state = pool.get("state", "UNKNOWN")
    for s in ("ONLINE", "DEGRADED", "FAULTED", "OFFLINE", "UNAVAIL", "REMOVED"):
        lines.append(f'zfs_pool_state{{pool="{POOL}",state="{s}"}} {1 if s == state else 0}')

    def walk(vdev, path=""):
        vdev_type = vdev.get("vdev_type")
        name = vdev.get("name", "")
        if vdev_type == "disk":
            drive = name.split("_")[-1] if "_" in name else name
            for m in ("read_errors", "write_errors", "checksum_errors"):
                lines.append(f'zfs_vdev_{m}{{pool="{POOL}",drive="{drive}"}} {vdev.get(m, 0)}')
        for child in vdev.get("vdevs", {}).values():
            walk(child, path + "/" + name)

    root = pool.get("vdevs", {}).get(POOL)
    if root:
        walk(root)

    scan = pool.get("scan_stats", {})
    if scan:
        lines.append(f'zfs_scrub_errors{{pool="{POOL}"}} {scan.get("errors", 0)}')
        lines.append(f'zfs_scrub_state{{pool="{POOL}",state="{scan.get("state","")}"}} 1')
        end_ts = parse_date_to_epoch(scan.get("end_time", ""))
        if end_ts:
            lines.append(f'zfs_scrub_last_finish_timestamp_seconds{{pool="{POOL}"}} {end_ts}')


def collect_smart_metrics(lines):
    for drive, path in DRIVES.items():
        data = run_json(["smartctl", "-a", "-d", "sat", "-j", path])
        if not data:
            lines.append(f'smart_up{{drive="{drive}"}} 0')
            continue
        lines.append(f'smart_up{{drive="{drive}"}} 1')

        passed = data.get("smart_status", {}).get("passed")
        if passed is not None:
            lines.append(f'smart_health_passed{{drive="{drive}"}} {1 if passed else 0}')

        temp = data.get("temperature", {}).get("current")
        if temp is not None:
            lines.append(f'smart_temperature_celsius{{drive="{drive}"}} {temp}')

        for attr in data.get("ata_smart_attributes", {}).get("table", []):
            metric = SMART_ATTR_IDS.get(attr.get("id"))
            if metric:
                raw = attr.get("raw", {}).get("value")
                if raw is not None:
                    lines.append(f'smart_{metric}{{drive="{drive}"}} {raw}')


def collect_backup_metrics(lines):
    for job, status_file in BACKUP_STATUS_FILES.items():
        try:
            with open(status_file) as f:
                status = json.load(f)
        except Exception:
            continue
        if "last_run_timestamp" in status:
            lines.append(f'backup_last_run_timestamp_seconds{{job="{job}"}} {status["last_run_timestamp"]}')
        if "last_success_timestamp" in status:
            lines.append(f'backup_last_success_timestamp_seconds{{job="{job}"}} {status["last_success_timestamp"]}')
        if "last_run_success" in status:
            lines.append(f'backup_last_run_success{{job="{job}"}} {1 if status["last_run_success"] else 0}')
        if "last_run_duration_seconds" in status:
            lines.append(f'backup_last_run_duration_seconds{{job="{job}"}} {status["last_run_duration_seconds"]}')


def generate_metrics():
    lines = [f"# generated {int(time.time())}"]
    collect_zfs_metrics(lines)
    collect_smart_metrics(lines)
    collect_backup_metrics(lines)
    return "\n".join(lines) + "\n"


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/metrics":
            self.send_response(404)
            self.end_headers()
            return
        body = generate_metrics().encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        pass  # keep journal quiet, rely on Alloy scrape logs for visibility


if __name__ == "__main__":
    HTTPServer(("0.0.0.0", LISTEN_PORT), Handler).serve_forever()
