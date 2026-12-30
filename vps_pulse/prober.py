"""Cross-platform network prober (Windows / macOS / Linux) and zero-agent SSH collector."""

from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

IS_WINDOWS = sys.platform == "win32"
IS_MACOS = sys.platform == "darwin"


def _subprocess_kwargs() -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if IS_WINDOWS:
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return kwargs


def get_local_ip(bind_ip: str = "") -> str | None:
    """Detect local outbound IPv4 address without invoking OS-specific tools."""
    if bind_ip:
        return bind_ip
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("1.1.1.1", 53))
        ip = sock.getsockname()[0]
        if ip and not ip.startswith("127.") and not ip.startswith("169.254."):
            return ip
    except Exception:
        pass
    finally:
        sock.close()
    return None


def _stats_from_rtts(rtts: list[float], total_count: int) -> dict[str, Any]:
    total = max(1, total_count)
    received = min(total, len(rtts))
    loss = round((total - received) / total * 100.0, 1)
    if not rtts:
        return {"loss": 100.0, "min": None, "avg": None, "max": None, "sd": None, "ok": False}
    rtts_sorted = sorted(rtts)
    avg = sum(rtts_sorted) / len(rtts_sorted)
    variance = sum((x - avg) ** 2 for x in rtts_sorted) / len(rtts_sorted)
    return {
        "loss": loss,
        "min": round(rtts_sorted[0], 1),
        "avg": round(avg, 1),
        "max": round(rtts_sorted[-1], 1),
        "sd": round(variance**0.5, 2),
        "ok": True,
    }


def parse_windows_ping_output(stdout: str, expected_count: int) -> dict[str, Any]:
    """Locale-independent parser for Windows ping.exe output (EN/ZH/JA/DE/etc.)."""
    rtts: list[float] = []
    for line in stdout.splitlines():
        if "ttl=" not in line.lower():
            continue
        m = re.search(r"([<=])\s*(\d+(?:\.\d+)?)\s*ms", line, re.IGNORECASE)
        if m:
            op, num = m.group(1), float(m.group(2))
            rtts.append(0.5 if op == "<" and num <= 1.0 else num)
    return _stats_from_rtts(rtts, expected_count)


def parse_posix_ping_output(stdout: str) -> dict[str, Any]:
    """Parse macOS (BSD) and Linux (iputils) ping -q output."""
    pkt = re.search(
        r"(\d+)\s+packets transmitted,\s+(\d+)\s+(?:packets\s+)?received,.*?([0-9.]+)%\s+packet loss",
        stdout,
    )
    rtt = re.search(
        r"(?:min/avg/max/(?:stddev|mdev))\s*=\s*([0-9.]+)/([0-9.]+)/([0-9.]+)/([0-9.]+)\s*ms",
        stdout,
    )
    if pkt and rtt:
        return {
            "loss": round(float(pkt.group(3)), 1),
            "min": round(float(rtt.group(1)), 1),
            "avg": round(float(rtt.group(2)), 1),
            "max": round(float(rtt.group(3)), 1),
            "sd": round(float(rtt.group(4)), 2),
            "ok": True,
        }
    if pkt:
        return {
            "loss": round(float(pkt.group(3)), 1),
            "min": None,
            "avg": None,
            "max": None,
            "sd": None,
            "ok": False,
        }
    return {"loss": 100.0, "min": None, "avg": None, "max": None, "sd": None, "ok": False}


def ping_host(host: str, src_ip: str | None = None, count: int = 6, timeout_ms: int = 1000) -> dict[str, Any]:
    """Run native ICMP ping on Windows, macOS, or Linux."""
    if not host:
        return {"loss": 100.0, "min": None, "avg": None, "max": None, "sd": None, "ok": False}

    if IS_WINDOWS:
        # Windows ping waits ~1s between packets, so cap count at 4 for responsive polling
        win_count = min(count, 4)
        cmd = ["ping", "-n", str(win_count), "-w", str(timeout_ms)]
        if src_ip:
            cmd += ["-S", src_ip]
        cmd.append(host)
        try:
            res = subprocess.run(cmd, timeout=win_count * 2 + 6, **_subprocess_kwargs())
            return parse_windows_ping_output(res.stdout, win_count)
        except Exception:
            return {"loss": 100.0, "min": None, "avg": None, "max": None, "sd": None, "ok": False}

    if IS_MACOS:
        cmd = ["ping", "-c", str(count), "-i", "0.15", "-W", str(timeout_ms), "-q"]
        if src_ip:
            cmd += ["-S", src_ip]
        cmd.append(host)
    else:
        timeout_sec = max(1, int(round(timeout_ms / 1000.0)))
        cmd = ["ping", "-c", str(count), "-i", "0.2", "-W", str(timeout_sec), "-q"]
        if src_ip:
            cmd += ["-I", src_ip]
        cmd.append(host)

    try:
        res = subprocess.run(cmd, timeout=14, **_subprocess_kwargs())
        return parse_posix_ping_output(res.stdout)
    except Exception:
        return {"loss": 100.0, "min": None, "avg": None, "max": None, "sd": None, "ok": False}


def tcp_probe_host(
    host: str,
    port: int = 443,
    src_ip: str | None = None,
    count: int = 5,
    timeout: float = 0.8,
) -> dict[str, Any]:
    """Pure-Python TCP connect latency probe (100% identical across Windows/macOS/Linux)."""
    if not host:
        return {"loss": 100.0, "min": None, "avg": None, "max": None, "sd": None, "ok": False}

    try:
        infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
        target_addr = infos[0][4]
    except Exception:
        return {"loss": 100.0, "min": None, "avg": None, "max": None, "sd": None, "ok": False}

    rtts: list[float] = []
    for i in range(count):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            if src_ip:
                sock.bind((src_ip, 0))
            t0 = time.monotonic()
            sock.connect(target_addr)
            rtts.append((time.monotonic() - t0) * 1000.0)
        except Exception:
            pass
        finally:
            sock.close()
        if i + 1 < count:
            time.sleep(0.15)
    return _stats_from_rtts(rtts, count)


def _ssh_control_dir() -> Path:
    ctrl_dir = Path(tempfile.gettempdir()) / "vps-pulse-ssh"
    ctrl_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(ctrl_dir, 0o700)
    except Exception:
        pass
    return ctrl_dir


def build_remote_script(check_services: list[str], isp_targets: list[dict[str, str]]) -> str:
    """Build POSIX sh telemetry script executed on the remote Linux VPS via stdin."""
    services = " ".join(check_services)
    isp_lines = []
    for target in isp_targets:
        key = target["key"]
        host = target["host"]
        isp_lines.append(
            f'echo "ISP_{key}:$(ping -c 4 -i 0.2 -W 1 -q {host} 2>/dev/null | tr "\\n" " ")"'
        )
    isp_block = "\n".join(isp_lines)
    svc_block = ""
    if services:
        svc_block = (
            f"for s in {services}; do\n"
            '  echo "SVC_${s}:$(systemctl is-active "$s" 2>/dev/null || echo inactive)"\n'
            "done"
        )

    return "\n".join(
        [
            'echo "UPTIME:$(cut -d\' \' -f1 /proc/uptime 2>/dev/null)"',
            'echo "CORES:$(nproc 2>/dev/null || grep -c ^processor /proc/cpuinfo)"',
            'echo "LOAD:$(cut -d\' \' -f1 /proc/loadavg 2>/dev/null)"',
            'echo "MEM:$(awk \'/^MemTotal:/{t=$2} /^MemAvailable:/{a=$2} END{print t, a}\' /proc/meminfo 2>/dev/null)"',
            'echo "DISK:$(df -k / | awk \'NR==2{print $2, $3}\')"',
            'echo "NET:$(awk \'NR>2 && $1 !~ /lo:/ {rx+=$2; tx+=$10} END{printf "%.0f %.0f\\n", rx, tx}\' /proc/net/dev 2>/dev/null)"',
            'echo "CPU1:$(head -n1 /proc/stat 2>/dev/null)"',
            "sleep 0.6",
            'echo "CPU2:$(head -n1 /proc/stat 2>/dev/null)"',
            svc_block,
            isp_block,
        ]
    ) + "\n"


def parse_remote_output(
    stdout: str,
    node_id: str,
    last_net: dict[str, tuple[float, int, int]],
) -> dict[str, Any]:
    """Parse structured telemetry lines returned by the remote Linux VPS."""
    data: dict[str, Any] = {"ssh_ok": True, "services": {}, "isp": {}}
    cpu1: list[int] | None = None
    cpu2: list[int] | None = None

    for line in stdout.splitlines():
        if line.startswith("UPTIME:"):
            try:
                data["uptime_h"] = round(float(line.split(":", 1)[1].strip()) / 3600.0, 1)
            except Exception:
                pass
        elif line.startswith("CORES:"):
            try:
                data["cores"] = int(line.split(":", 1)[1].strip())
            except Exception:
                pass
        elif line.startswith("LOAD:"):
            try:
                data["load1"] = float(line.split(":", 1)[1].strip())
            except Exception:
                pass
        elif line.startswith("MEM:"):
            parts = line.split(":", 1)[1].strip().split()
            if len(parts) == 2:
                try:
                    total_kb, avail_kb = int(parts[0]), int(parts[1])
                    used_kb = max(0, total_kb - avail_kb)
                    data["mem_total_gb"] = round(total_kb / 1048576.0, 2)
                    data["mem_used_gb"] = round(used_kb / 1048576.0, 2)
                    data["mem_pct"] = round(used_kb / total_kb * 100.0, 1) if total_kb else 0.0
                except Exception:
                    pass
        elif line.startswith("DISK:"):
            parts = line.split(":", 1)[1].strip().split()
            if len(parts) == 2:
                try:
                    total_kb, used_kb = int(parts[0]), int(parts[1])
                    data["disk_total_gb"] = round(total_kb / 1048576.0, 1)
                    data["disk_used_gb"] = round(used_kb / 1048576.0, 1)
                    data["disk_pct"] = round(used_kb / total_kb * 100.0, 1) if total_kb else 0.0
                except Exception:
                    pass
        elif line.startswith("NET:"):
            parts = line.split(":", 1)[1].strip().split()
            if len(parts) == 2:
                try:
                    rx, tx = int(float(parts[0])), int(float(parts[1]))
                    data["rx_bytes"] = rx
                    data["tx_bytes"] = tx
                    now = time.time()
                    prev = last_net.get(node_id)
                    if prev and now > prev[0] and rx >= prev[1] and tx >= prev[2]:
                        dt = now - prev[0]
                        data["rx_bps"] = round((rx - prev[1]) / dt)
                        data["tx_bps"] = round((tx - prev[2]) / dt)
                    else:
                        data["rx_bps"] = 0
                        data["tx_bps"] = 0
                    last_net[node_id] = (now, rx, tx)
                except Exception:
                    pass
        elif line.startswith("CPU1:"):
            try:
                cpu1 = [int(x) for x in line.split(":", 1)[1].strip().split()[1:9]]
            except Exception:
                pass
        elif line.startswith("CPU2:"):
            try:
                cpu2 = [int(x) for x in line.split(":", 1)[1].strip().split()[1:9]]
            except Exception:
                pass
        elif line.startswith("SVC_"):
            k, v = line.split(":", 1)
            data["services"][k[4:]] = v.strip()
        elif line.startswith("ISP_"):
            k, v = line.split(":", 1)
            key = k[4:]
            pkt = re.search(r"([0-9.]+)%\s+packet loss", v)
            rtt = re.search(
                r"(?:min/avg/max/(?:mdev|stddev))\s*=\s*([0-9.]+)/([0-9.]+)/([0-9.]+)/([0-9.]+)",
                v,
            )
            loss = float(pkt.group(1)) if pkt else 100.0
            avg = round(float(rtt.group(2)), 1) if rtt else None
            data["isp"][key] = {"loss": round(loss, 1), "avg": avg}

    if cpu1 and cpu2 and len(cpu1) >= 4 and len(cpu2) >= 4:
        d_total = sum(cpu2) - sum(cpu1)
        d_idle = (cpu2[3] + (cpu2[4] if len(cpu2) > 4 else 0)) - (
            cpu1[3] + (cpu1[4] if len(cpu1) > 4 else 0)
        )
        if d_total > 0:
            data["cpu_pct"] = round(max(0.0, min(100.0, (d_total - d_idle) / d_total * 100.0)), 1)

    return data


def collect_remote_ssh(
    node: dict[str, Any],
    isp_targets: list[dict[str, str]],
    src_ip: str | None,
    last_net: dict[str, tuple[float, int, int]],
) -> dict[str, Any]:
    """Collect remote Linux VPS telemetry over SSH without installing any agent."""
    if not node.get("ssh_enabled", True):
        return {"ssh_ok": None, "disabled": True, "services": {}, "isp": {}}

    ssh_target = node.get("ssh_host") or node.get("host")
    if not ssh_target:
        return {"ssh_ok": False, "error": "Missing SSH host", "services": {}, "isp": {}}

    if node.get("ssh_user") and "@" not in ssh_target and not node.get("ssh_host"):
        target_spec = f"{node['ssh_user']}@{ssh_target}"
    elif node.get("ssh_user") and "@" not in ssh_target:
        target_spec = f"{node['ssh_user']}@{ssh_target}"
    else:
        target_spec = ssh_target

    strict_hk = node.get("strict_host_key", "accept-new")
    cmd = [
        "ssh",
        "-o",
        f"StrictHostKeyChecking={strict_hk}",
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=6",
        "-o",
        "ServerAliveInterval=5",
    ]

    # ControlMaster is POSIX-only; Windows OpenSSH does not support Unix socket multiplexing
    if not IS_WINDOWS:
        ctrl_path = str(_ssh_control_dir() / "ctrl-%r@%h-%p")
        cmd += [
            "-o",
            "ControlMaster=auto",
            "-o",
            "ControlPersist=300",
            "-o",
            f"ControlPath={ctrl_path}",
        ]

    ssh_port = int(node.get("ssh_port", 22) or 22)
    if ssh_port != 22 and not node.get("ssh_host"):
        cmd += ["-p", str(ssh_port)]
    elif ssh_port != 22:
        cmd += ["-p", str(ssh_port)]

    ssh_key = str(node.get("ssh_key", "")).strip()
    if ssh_key:
        cmd += ["-i", str(Path(ssh_key).expanduser())]

    if node.get("ssh_bind_local") and src_ip:
        cmd += ["-o", f"BindAddress={src_ip}"]

    # Pass script via stdin to `sh -s` to avoid Windows command-line quoting/newline issues
    cmd += [target_spec, "sh", "-s"]
    remote_script = build_remote_script(node.get("check_services", []), isp_targets)

    try:
        res = subprocess.run(cmd, input=remote_script, timeout=18, **_subprocess_kwargs())
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "").strip()
            return {"ssh_ok": False, "error": err[:160] or f"ssh exited {res.returncode}", "services": {}, "isp": {}}
    except FileNotFoundError:
        return {"ssh_ok": False, "error": "ssh binary not found in PATH", "services": {}, "isp": {}}
    except Exception as exc:
        return {"ssh_ok": False, "error": str(exc)[:160], "services": {}, "isp": {}}

    return parse_remote_output(res.stdout, node["id"], last_net)


def collect_node(
    node: dict[str, Any],
    isp_targets: list[dict[str, str]],
    src_ip: str | None,
    last_net: dict[str, tuple[float, int, int]],
) -> tuple[str, dict[str, Any]]:
    probe_host = node.get("host") or node.get("ssh_host", "")
    if node.get("probe_mode") == "tcp":
        probe = tcp_probe_host(probe_host, int(node.get("port", 443)), src_ip, count=5)
    else:
        probe = ping_host(probe_host, src_ip, count=6)

    remote = collect_remote_ssh(node, isp_targets, src_ip, last_net)
    return (
        node["id"],
        {
            "ts": int(time.time()),
            "probe": probe,
            "remote": remote,
        },
    )
