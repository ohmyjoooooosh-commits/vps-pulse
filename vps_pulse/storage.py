"""History persistence, peak-hour aggregation, demo fixtures, and AI-ready summary."""

from __future__ import annotations

import json
import math
import time
from datetime import datetime
from pathlib import Path
from typing import Any


def empty_history(nodes: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "nodes": {n["id"]: [] for n in nodes},
        "baseline": [],
        "last_updated": None,
    }


def load_history(history_file: Path, nodes: list[dict[str, Any]]) -> dict[str, Any]:
    data = empty_history(nodes)
    if not history_file.exists():
        return data
    try:
        loaded = json.loads(history_file.read_text(encoding="utf-8"))
        if isinstance(loaded, dict) and isinstance(loaded.get("nodes"), dict):
            data["nodes"] = loaded["nodes"]
            data["baseline"] = loaded.get("baseline", [])
            data["last_updated"] = loaded.get("last_updated")
            for n in nodes:
                data["nodes"].setdefault(n["id"], [])
    except Exception:
        pass
    return data


def save_history(history_file: Path, history: dict[str, Any]) -> None:
    history_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = history_file.with_suffix(".tmp")
    payload = json.dumps(history, ensure_ascii=False)
    for attempt in range(3):
        try:
            tmp.write_text(payload, encoding="utf-8")
            tmp.replace(history_file)
            return
        except PermissionError:
            # Guard against transient antivirus file locks on Windows
            if attempt < 2:
                time.sleep(0.05)
        except Exception:
            return


def compute_peak_summary(
    history: dict[str, Any],
    nodes: list[dict[str, Any]],
    isp_targets: list[dict[str, str]],
    peak_hours: list[int] | tuple[int, int] = (21, 23),
) -> dict[str, Any]:
    """Aggregate samples from the most recent peak window (within the last 24h)."""
    start_h, end_h = int(peak_hours[0]), int(peak_hours[1])
    cutoff = time.time() - 86400
    out: dict[str, Any] = {}

    for n in nodes:
        samples = history.get("nodes", {}).get(n["id"], [])
        peak = [
            s
            for s in samples
            if s.get("ts", 0) >= cutoff and start_h <= datetime.fromtimestamp(s["ts"]).hour < end_h
        ]
        if not peak:
            out[n["id"]] = None
            continue

        rtts = [s["probe"]["avg"] for s in peak if s.get("probe", {}).get("avg") is not None]
        losses = [s["probe"]["loss"] for s in peak if s.get("probe", {}).get("loss") is not None]
        isp_agg: dict[str, Any] = {}
        for target in isp_targets:
            k = target["key"]
            vals = [s["remote"]["isp"][k] for s in peak if s.get("remote", {}).get("isp", {}).get(k)]
            if vals:
                avgs = [v["avg"] for v in vals if v.get("avg") is not None]
                ls = [v["loss"] for v in vals if v.get("loss") is not None]
                isp_agg[k] = {
                    "avg": round(sum(avgs) / len(avgs), 1) if avgs else None,
                    "loss": round(sum(ls) / len(ls), 1) if ls else None,
                }
        out[n["id"]] = {
            "count": len(peak),
            "avg_ms": round(sum(rtts) / len(rtts), 1) if rtts else None,
            "max_ms": round(max(rtts), 1) if rtts else None,
            "avg_loss": round(sum(losses) / len(losses), 1) if losses else None,
            "isp": isp_agg,
            "samples": peak[-40:],
        }
    return out


def classify_node_state(probe: dict[str, Any] | None, has_data: bool) -> str:
    if not has_data or not probe:
        return "idle"
    avg = probe.get("avg")
    loss = probe.get("loss", 100.0)
    if avg is None or loss >= 10:
        return "bad"
    if loss > 0 or avg >= 260:
        return "warn"
    return "ok"


def build_summary(
    cfg: dict[str, Any],
    history: dict[str, Any],
    local_ip: str | None = None,
) -> dict[str, Any]:
    """Build a compact, low-token JSON summary designed for AI agents and CLI scripts."""
    nodes = cfg.get("nodes", [])
    isp_targets = cfg.get("isp_targets", [])
    peak_hours = cfg.get("peak_hours", [21, 23])
    peaks = compute_peak_summary(history, nodes, isp_targets, peak_hours)
    baseline_list = history.get("baseline", [])
    baseline_last = baseline_list[-1] if baseline_list else None

    alerts: list[dict[str, Any]] = []
    node_summaries: list[dict[str, Any]] = []

    for n in nodes:
        nid = n["id"]
        samples = history.get("nodes", {}).get(nid, [])
        last = samples[-1] if samples else None
        probe = (last or {}).get("probe", {})
        remote = (last or {}).get("remote", {})
        state = classify_node_state(probe, bool(samples))
        peak = peaks.get(nid)

        if state in ("warn", "bad"):
            alerts.append(
                {
                    "node": nid,
                    "severity": state,
                    "reason": f"probe avg={probe.get('avg')}ms loss={probe.get('loss')}%",
                }
            )
        if remote.get("ssh_ok") is False:
            alerts.append(
                {
                    "node": nid,
                    "severity": "bad",
                    "reason": f"ssh failed: {remote.get('error', 'unknown')}",
                }
            )
        for svc, status in (remote.get("services") or {}).items():
            if status != "active":
                alerts.append(
                    {
                        "node": nid,
                        "severity": "bad",
                        "reason": f"service '{svc}' is {status}",
                    }
                )
        for k, metric_name in (("cpu_pct", "CPU"), ("mem_pct", "Memory"), ("disk_pct", "Disk")):
            val = remote.get(k)
            if isinstance(val, (int, float)) and val >= 85:
                alerts.append(
                    {
                        "node": nid,
                        "severity": "warn",
                        "reason": f"{metric_name} high ({val}%)",
                    }
                )

        node_summaries.append(
            {
                "id": nid,
                "name": n["name"],
                "host": n["host"],
                "probe_mode": n["probe_mode"],
                "state": state,
                "sample_count": len(samples),
                "latest_ts": (last or {}).get("ts"),
                "probe": probe if samples else None,
                "remote": {
                    "ssh_ok": remote.get("ssh_ok"),
                    "error": remote.get("error"),
                    "uptime_h": remote.get("uptime_h"),
                    "cpu_pct": remote.get("cpu_pct"),
                    "load1": remote.get("load1"),
                    "cores": remote.get("cores"),
                    "mem_pct": remote.get("mem_pct"),
                    "mem_used_gb": remote.get("mem_used_gb"),
                    "mem_total_gb": remote.get("mem_total_gb"),
                    "disk_pct": remote.get("disk_pct"),
                    "rx_bps": remote.get("rx_bps"),
                    "tx_bps": remote.get("tx_bps"),
                    "services": remote.get("services", {}),
                    "isp": remote.get("isp", {}),
                }
                if samples
                else None,
                "peak": {
                    "count": peak["count"],
                    "avg_ms": peak["avg_ms"],
                    "max_ms": peak["max_ms"],
                    "avg_loss": peak["avg_loss"],
                    "isp": peak["isp"],
                }
                if peak
                else None,
            }
        )

    return {
        "last_updated": history.get("last_updated"),
        "local_ip": local_ip,
        "baseline": baseline_last,
        "peak_hours": peak_hours,
        "node_count": len(nodes),
        "alert_count": len(alerts),
        "alerts": alerts,
        "nodes": node_summaries,
    }


def generate_demo_bundle() -> tuple[dict[str, Any], dict[str, Any]]:
    """Generate realistic synthetic config & history for --demo mode (zero real IPs)."""
    now = int(time.time())
    demo_cfg: dict[str, Any] = {
        "poll_interval": 60,
        "max_samples": 720,
        "peak_hours": [21, 23],
        "baseline_target": {"label": "Cloudflare DNS", "host": "1.1.1.1"},
        "bind_ip": "",
        "isp_preset": "cn-tri",
        "isp_targets": [
            {"key": "ct", "label": "电信", "label_en": "CT", "host": "202.96.128.86"},
            {"key": "cu", "label": "联通", "label_en": "CU", "host": "221.5.88.88"},
            {"key": "cm", "label": "移动", "label_en": "CM", "host": "211.136.192.6"},
        ],
        "nodes": [
            {
                "id": "demo-la",
                "name": "Los Angeles Premium",
                "subtitle": "US West · 1 vCPU · 1 GB · Demo",
                "host": "203.0.113.10",
                "probe_mode": "icmp",
                "port": 443,
                "ssh_enabled": True,
                "ssh_host": "",
                "ssh_user": "root",
                "ssh_port": 22,
                "ssh_key": "",
                "ssh_bind_local": False,
                "strict_host_key": "accept-new",
                "quota_gb": 1000,
                "check_services": ["nginx", "docker"],
            },
            {
                "id": "demo-tokyo",
                "name": "Tokyo Edge",
                "subtitle": "Japan · 2 vCPU · 2 GB · Demo",
                "host": "198.51.100.24",
                "probe_mode": "tcp",
                "port": 443,
                "ssh_enabled": True,
                "ssh_host": "",
                "ssh_user": "ubuntu",
                "ssh_port": 22,
                "ssh_key": "",
                "ssh_bind_local": False,
                "strict_host_key": "accept-new",
                "quota_gb": 2000,
                "check_services": ["caddy", "wireguard"],
            },
        ],
    }

    hist = empty_history(demo_cfg["nodes"])
    hist["last_updated"] = now

    for i in range(48):
        ts = now - (47 - i) * 60
        wave = math.sin(i / 4.2)
        hist["baseline"].append({"ts": ts, "avg": round(18.5 + wave * 1.8, 1), "loss": 0.0})

        la_avg = round(154.0 + wave * 4.5 + (i % 5) * 0.6, 1)
        hist["nodes"]["demo-la"].append(
            {
                "ts": ts,
                "probe": {
                    "loss": 0.0,
                    "min": round(la_avg - 1.2, 1),
                    "avg": la_avg,
                    "max": round(la_avg + 3.4, 1),
                    "sd": 0.65,
                    "ok": True,
                },
                "remote": {
                    "ssh_ok": True,
                    "uptime_h": round(142.0 + i / 60.0, 1),
                    "cores": 1,
                    "load1": round(0.08 + abs(wave) * 0.12, 2),
                    "cpu_pct": round(6.5 + abs(wave) * 9.0, 1),
                    "mem_total_gb": 0.96,
                    "mem_used_gb": 0.34,
                    "mem_pct": 35.4,
                    "disk_total_gb": 20.0,
                    "disk_used_gb": 5.8,
                    "disk_pct": 29.0,
                    "rx_bytes": 42_500_000_000 + i * 2_400_000,
                    "tx_bytes": 38_100_000_000 + i * 2_100_000,
                    "rx_bps": int(420_000 + abs(wave) * 650_000),
                    "tx_bps": int(360_000 + abs(wave) * 520_000),
                    "services": {"nginx": "active", "docker": "active"},
                    "isp": {
                        "ct": {"loss": 0.0, "avg": round(148.2 + wave * 2.1, 1)},
                        "cu": {"loss": 0.0, "avg": round(156.5 + wave * 2.4, 1)},
                        "cm": {"loss": 0.0, "avg": round(162.8 + wave * 3.0, 1)},
                    },
                },
            }
        )

        # Simulate mild evening jitter on the Tokyo node so users see warn ticks too
        spike = 18.0 if i in (18, 19, 34) else 0.0
        loss = 2.0 if i in (19, 34) else 0.0
        tk_avg = round(68.0 + math.cos(i / 3.5) * 3.2 + spike, 1)
        hist["nodes"]["demo-tokyo"].append(
            {
                "ts": ts,
                "probe": {
                    "loss": loss,
                    "min": round(tk_avg - 2.0, 1),
                    "avg": tk_avg,
                    "max": round(tk_avg + 9.5, 1),
                    "sd": 1.85,
                    "ok": True,
                },
                "remote": {
                    "ssh_ok": True,
                    "uptime_h": round(318.5 + i / 60.0, 1),
                    "cores": 2,
                    "load1": round(0.24 + abs(wave) * 0.25, 2),
                    "cpu_pct": round(14.2 + abs(wave) * 18.0, 1),
                    "mem_total_gb": 1.95,
                    "mem_used_gb": 0.89,
                    "mem_pct": 45.6,
                    "disk_total_gb": 40.0,
                    "disk_used_gb": 14.2,
                    "disk_pct": 35.5,
                    "rx_bytes": 118_000_000_000 + i * 4_800_000,
                    "tx_bytes": 109_000_000_000 + i * 4_500_000,
                    "rx_bps": int(1_150_000 + abs(wave) * 1_800_000),
                    "tx_bps": int(980_000 + abs(wave) * 1_400_000),
                    "services": {"caddy": "active", "wireguard": "active"},
                    "isp": {
                        "ct": {"loss": 0.0, "avg": round(72.4 + wave * 4.0, 1)},
                        "cu": {"loss": 0.0 if i != 19 else 25.0, "avg": round(64.8 + wave * 3.1, 1)},
                        "cm": {"loss": 0.0, "avg": round(81.2 + wave * 5.2, 1)},
                    },
                },
            }
        )

    return demo_cfg, hist
