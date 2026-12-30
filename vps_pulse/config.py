"""Configuration management and ~/.ssh/config auto-discovery."""

from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path
from typing import Any

ISP_PRESETS: dict[str, list[dict[str, str]]] = {
    "cn-tri": [
        {"key": "ct", "label": "电信", "label_en": "CT", "host": "202.96.128.86"},
        {"key": "cu", "label": "联通", "label_en": "CU", "host": "221.5.88.88"},
        {"key": "cm", "label": "移动", "label_en": "CM", "host": "211.136.192.6"},
    ],
    "cn-north": [
        {"key": "ct", "label": "电信", "label_en": "CT", "host": "219.141.136.10"},
        {"key": "cu", "label": "联通", "label_en": "CU", "host": "202.106.0.20"},
        {"key": "cm", "label": "移动", "label_en": "CM", "host": "221.130.33.52"},
    ],
    "global": [
        {"key": "cf", "label": "Cloudflare", "label_en": "Cloudflare", "host": "1.1.1.1"},
        {"key": "gg", "label": "Google", "label_en": "Google", "host": "8.8.8.8"},
        {"key": "q9", "label": "Quad9", "label_en": "Quad9", "host": "9.9.9.9"},
    ],
}

DEFAULT_CONFIG: dict[str, Any] = {
    "poll_interval": 60,
    "max_samples": 720,
    "peak_hours": [21, 23],
    "baseline_target": {"label": "Cloudflare DNS", "host": "1.1.1.1"},
    "bind_ip": "",
    "isp_preset": "cn-tri",
    "isp_targets": copy.deepcopy(ISP_PRESETS["cn-tri"]),
    "nodes": [],
}


def default_config_path() -> Path:
    env_path = os.environ.get("VPS_PULSE_CONFIG")
    if env_path:
        return Path(env_path).expanduser().resolve()
    return Path.cwd() / "config.json"


def default_data_dir(config_path: Path) -> Path:
    env_dir = os.environ.get("VPS_PULSE_DATA_DIR")
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return config_path.parent / "data"


def slugify_id(raw: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", raw.strip().lower()).strip("-")
    return slug or "node"


def normalize_node(raw: dict[str, Any], index: int = 0) -> dict[str, Any]:
    host = str(raw.get("host", "")).strip()
    ssh_host = str(raw.get("ssh_host", "")).strip()
    name = str(raw.get("name", "")).strip() or ssh_host or host or f"Node {index + 1}"
    node_id = slugify_id(str(raw.get("id", "")).strip() or name)
    probe_mode = str(raw.get("probe_mode", "icmp")).strip().lower()
    if probe_mode not in ("icmp", "tcp"):
        probe_mode = "icmp"
    try:
        port = max(1, min(65535, int(raw.get("port", 443))))
    except (TypeError, ValueError):
        port = 443
    try:
        ssh_port = max(1, min(65535, int(raw.get("ssh_port", 22))))
    except (TypeError, ValueError):
        ssh_port = 22
    try:
        quota_gb = max(0, int(raw.get("quota_gb", 0)))
    except (TypeError, ValueError):
        quota_gb = 0

    services_raw = raw.get("check_services", [])
    if isinstance(services_raw, str):
        services = [s.strip() for s in re.split(r"[,\s]+", services_raw) if s.strip()]
    elif isinstance(services_raw, list):
        services = [str(s).strip() for s in services_raw if str(s).strip()]
    else:
        services = []
    # Restrict service names to safe systemd unit characters
    services = [s for s in services if re.fullmatch(r"[A-Za-z0-9_.@-]+", s)]

    strict_hk = str(raw.get("strict_host_key", "accept-new")).strip().lower()
    if strict_hk not in ("accept-new", "yes", "no"):
        strict_hk = "accept-new"

    return {
        "id": node_id,
        "name": name,
        "subtitle": str(raw.get("subtitle", "")).strip(),
        "host": host,
        "probe_mode": probe_mode,
        "port": port,
        "ssh_enabled": bool(raw.get("ssh_enabled", True)),
        "ssh_host": ssh_host,
        "ssh_user": str(raw.get("ssh_user", "")).strip(),
        "ssh_port": ssh_port,
        "ssh_key": str(raw.get("ssh_key", "")).strip(),
        "ssh_bind_local": bool(raw.get("ssh_bind_local", False)),
        "strict_host_key": strict_hk,
        "quota_gb": quota_gb,
        "check_services": services,
    }


def normalize_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if not isinstance(raw, dict):
        return cfg

    try:
        cfg["poll_interval"] = max(10, min(3600, int(raw.get("poll_interval", 60))))
    except (TypeError, ValueError):
        cfg["poll_interval"] = 60

    try:
        cfg["max_samples"] = max(60, min(10080, int(raw.get("max_samples", 720))))
    except (TypeError, ValueError):
        cfg["max_samples"] = 720

    peak = raw.get("peak_hours", [21, 23])
    if isinstance(peak, list) and len(peak) == 2:
        try:
            start_h = max(0, min(23, int(peak[0])))
            end_h = max(1, min(24, int(peak[1])))
            if start_h < end_h:
                cfg["peak_hours"] = [start_h, end_h]
        except (TypeError, ValueError):
            pass

    baseline = raw.get("baseline_target")
    if isinstance(baseline, dict) and str(baseline.get("host", "")).strip():
        cfg["baseline_target"] = {
            "label": str(baseline.get("label", "Baseline")).strip() or "Baseline",
            "host": str(baseline.get("host", "1.1.1.1")).strip(),
        }

    cfg["bind_ip"] = str(raw.get("bind_ip", "")).strip()

    preset = str(raw.get("isp_preset", "cn-tri")).strip()
    cfg["isp_preset"] = preset if preset in ISP_PRESETS or preset == "custom" else "cn-tri"

    raw_isps = raw.get("isp_targets")
    if isinstance(raw_isps, list) and raw_isps:
        cleaned = []
        for idx, item in enumerate(raw_isps):
            if not isinstance(item, dict):
                continue
            host = str(item.get("host", "")).strip()
            if not host or not re.fullmatch(r"[A-Za-z0-9._:-]+", host):
                continue
            key = slugify_id(str(item.get("key", f"isp{idx}")))
            label = str(item.get("label", key)).strip() or key
            label_en = str(item.get("label_en", label)).strip() or label
            cleaned.append({"key": key, "label": label, "label_en": label_en, "host": host})
        if cleaned:
            cfg["isp_targets"] = cleaned
    elif cfg["isp_preset"] in ISP_PRESETS:
        cfg["isp_targets"] = copy.deepcopy(ISP_PRESETS[cfg["isp_preset"]])

    seen_ids: set[str] = set()
    nodes: list[dict[str, Any]] = []
    for idx, item in enumerate(raw.get("nodes", []) if isinstance(raw.get("nodes"), list) else []):
        if not isinstance(item, dict):
            continue
        node = normalize_node(item, idx)
        if not node["host"] and not node["ssh_host"]:
            continue
        base_id = node["id"]
        suffix = 2
        while node["id"] in seen_ids:
            node["id"] = f"{base_id}-{suffix}"
            suffix += 1
        seen_ids.add(node["id"])
        nodes.append(node)
    cfg["nodes"] = nodes
    return cfg


def load_config(path: Path) -> dict[str, Any]:
    if not path.exists():
        return normalize_config(None)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return normalize_config(data)
    except Exception:
        return normalize_config(None)


def save_config(path: Path, cfg: dict[str, Any]) -> dict[str, Any]:
    normalized = normalize_config(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(normalized, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)
    return normalized


def discover_ssh_config(ssh_config_path: Path | None = None) -> list[dict[str, Any]]:
    """Parse ~/.ssh/config (cross-platform) and return importable host entries."""
    path = ssh_config_path or (Path.home() / ".ssh" / "config")
    if not path.exists():
        return []

    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception:
        return []

    entries: list[dict[str, Any]] = []
    current_aliases: list[str] = []
    current_props: dict[str, str] = {}

    def flush() -> None:
        for alias in current_aliases:
            if any(ch in alias for ch in ("*", "?", "!")):
                continue
            hostname = current_props.get("hostname", alias)
            if hostname in ("localhost", "127.0.0.1", "::1") or alias in ("github.com", "gitlab.com"):
                continue
            try:
                port = int(current_props.get("port", "22"))
            except ValueError:
                port = 22
            entries.append(
                {
                    "id": slugify_id(alias),
                    "name": alias,
                    "host": hostname,
                    "ssh_host": alias,
                    "ssh_user": current_props.get("user", ""),
                    "ssh_port": port,
                    "ssh_key": current_props.get("identityfile", ""),
                    "probe_mode": "icmp",
                    "port": 443,
                    "ssh_enabled": True,
                }
            )

    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = re.split(r"[\s=]+", line, maxsplit=1)
        if len(parts) < 2:
            continue
        key, val = parts[0].lower(), parts[1].strip().strip('"')
        if key == "host":
            if current_aliases:
                flush()
            current_aliases = [a for a in val.split() if a]
            current_props = {}
        elif current_aliases and key in ("hostname", "user", "port", "identityfile"):
            current_props.setdefault(key, val)

    if current_aliases:
        flush()

    return entries
