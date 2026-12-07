#!/usr/bin/env python3
"""Sync container cgroup resource limits into /run/cproc/* atomically."""

import math
import os
import re
import time

CPROC_DIR = "/run/cproc"
BOOT_TIME_FILE = os.path.join(CPROC_DIR, ".boot_time")
CPU_LINE_RE = re.compile(r"^cpu(\d+)\b")


def read_str(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return None


def atomic_write(path, content):
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(content)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def get_host_meminfo_kb():
    data = {}
    raw = read_str("/proc/meminfo") or ""
    for line in raw.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        parts = v.strip().split()
        if parts and parts[0].isdigit():
            data[k] = int(parts[0])
    return data


def get_cgroup_mem_kb(host_total_kb):
    # cgroup v2
    max_raw = read_str("/sys/fs/cgroup/memory.max")
    cur_raw = read_str("/sys/fs/cgroup/memory.current")
    stat_raw = read_str("/sys/fs/cgroup/memory.stat")

    # cgroup v1 fallback
    if max_raw is None:
        max_raw = read_str("/sys/fs/cgroup/memory/memory.limit_in_bytes")
    if cur_raw is None:
        cur_raw = read_str("/sys/fs/cgroup/memory/memory.usage_in_bytes")
    if stat_raw is None:
        stat_raw = read_str("/sys/fs/cgroup/memory/memory.stat")

    total_kb = host_total_kb
    if max_raw and max_raw != "max" and max_raw.isdigit():
        val_kb = int(max_raw) // 1024
        if 0 < val_kb < host_total_kb:
            total_kb = val_kb

    used_kb = 0
    if cur_raw and cur_raw.isdigit():
        used_kb = min(total_kb, int(cur_raw) // 1024)

    stats = {}
    if stat_raw:
        for line in stat_raw.splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[1].isdigit():
                stats[parts[0]] = int(parts[1]) // 1024

    file_kb = stats.get("file", stats.get("cache", 0))
    inactive_file_kb = stats.get("inactive_file", 0)
    active_file_kb = stats.get("active_file", 0)
    anon_kb = stats.get("anon", stats.get("rss", used_kb))
    slab_kb = stats.get("slab", 0)
    shmem_kb = stats.get("shmem", 0)

    cached_kb = min(used_kb, file_kb)
    free_kb = max(0, total_kb - used_kb)
    avail_kb = min(total_kb, free_kb + max(cached_kb, inactive_file_kb))
    active_kb = min(used_kb, anon_kb + active_file_kb)
    inactive_kb = max(0, used_kb - active_kb)

    return {
        "total": total_kb,
        "free": free_kb,
        "avail": avail_kb,
        "cached": cached_kb,
        "active": active_kb,
        "inactive": inactive_kb,
        "slab": slab_kb,
        "shmem": shmem_kb,
    }


def get_cgroup_vcpus(host_blocks):
    host_cpus = max(1, len(host_blocks))
    # cgroup v2
    cpu_max = read_str("/sys/fs/cgroup/cpu.max")
    if cpu_max:
        parts = cpu_max.split()
        if len(parts) == 2 and parts[0] != "max" and parts[0].isdigit() and parts[1].isdigit():
            quota = int(parts[0])
            period = int(parts[1])
            if quota > 0 and period > 0:
                return min(host_cpus, max(1, math.ceil(quota / period)))
    # cgroup v1 fallback
    quota_raw = read_str("/sys/fs/cgroup/cpu/cpu.cfs_quota_us")
    period_raw = read_str("/sys/fs/cgroup/cpu/cpu.cfs_period_us")
    if quota_raw and period_raw and quota_raw.lstrip("-").isdigit() and period_raw.isdigit():
        quota = int(quota_raw)
        period = int(period_raw)
        if quota > 0 and period > 0:
            return min(host_cpus, max(1, math.ceil(quota / period)))
    return host_cpus


def get_boot_time():
    raw = read_str(BOOT_TIME_FILE)
    if raw:
        try:
            return float(raw)
        except ValueError:
            pass
    now = time.time()
    atomic_write(BOOT_TIME_FILE, f"{now:.6f}\n")
    return now


def sync_once(boot_time):
    host_mem = get_host_meminfo_kb()
    host_total_kb = host_mem.get("MemTotal", 524288)
    m = get_cgroup_mem_kb(host_total_kb)

    meminfo_lines = [
        f"MemTotal:       {m['total']:8d} kB",
        f"MemFree:        {m['free']:8d} kB",
        f"MemAvailable:   {m['avail']:8d} kB",
        f"Buffers:        {0:8d} kB",
        f"Cached:         {m['cached']:8d} kB",
        f"SwapCached:     {0:8d} kB",
        f"Active:         {m['active']:8d} kB",
        f"Inactive:       {m['inactive']:8d} kB",
        f"SwapTotal:      {0:8d} kB",
        f"SwapFree:       {0:8d} kB",
        f"Dirty:          {0:8d} kB",
        f"Writeback:      {0:8d} kB",
        f"AnonPages:      {max(0, m['active'] - m['shmem']):8d} kB",
        f"Mapped:         {0:8d} kB",
        f"Shmem:          {m['shmem']:8d} kB",
        f"KReclaimable:   {m['slab']:8d} kB",
        f"Slab:           {m['slab']:8d} kB",
        f"SReclaimable:   {m['slab']:8d} kB",
        f"SUnreclaim:     {0:8d} kB",
    ]
    atomic_write(os.path.join(CPROC_DIR, "meminfo"), "\n".join(meminfo_lines) + "\n")

    raw_cpuinfo = read_str("/proc/cpuinfo") or ""
    blocks = [b for b in raw_cpuinfo.split("\n\n") if b.strip()]
    vcpus = get_cgroup_vcpus(blocks)
    if blocks:
        selected = "\n\n".join(blocks[:vcpus]) + "\n"
        atomic_write(os.path.join(CPROC_DIR, "cpuinfo"), selected)

    raw_stat = read_str("/proc/stat")
    if raw_stat:
        filtered_stat = []
        for line in raw_stat.splitlines():
            m_cpu = CPU_LINE_RE.match(line)
            if m_cpu and int(m_cpu.group(1)) >= vcpus:
                continue
            filtered_stat.append(line)
        atomic_write(os.path.join(CPROC_DIR, "stat"), "\n".join(filtered_stat) + "\n")

    atomic_write(os.path.join(CPROC_DIR, "cpu_count"), f"{vcpus}\n")
    cpu_online = "0\n" if vcpus <= 1 else f"0-{vcpus - 1}\n"
    atomic_write(os.path.join(CPROC_DIR, "cpu_online"), cpu_online)

    uptime = max(0.01, time.time() - boot_time)
    atomic_write(os.path.join(CPROC_DIR, "uptime"), f"{uptime:.2f} {uptime * vcpus:.2f}\n")

    raw_load = read_str("/proc/loadavg") or "0.00 0.00 0.00 1/1 1"
    parts = raw_load.split()
    if len(parts) >= 5:
        atomic_write(os.path.join(CPROC_DIR, "loadavg"), " ".join(parts[:5]) + "\n")


def main():
    os.makedirs(CPROC_DIR, exist_ok=True)
    os.chmod(CPROC_DIR, 0o755)
    boot_time = get_boot_time()
    while True:
        try:
            sync_once(boot_time)
        except Exception as exc:
            print(f"[cproc-sync] sync error: {exc}", flush=True)
        time.sleep(2)


if __name__ == "__main__":
    main()
