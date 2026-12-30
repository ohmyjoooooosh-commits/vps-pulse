---
name: vps-pulse
description: Deploy, configure, and query VPS Pulse — a zero-agent, zero-open-port, 100% local VPS telemetry dashboard & CLI (Windows/macOS/Linux). Use when the user wants to set up local VPS monitoring, import hosts from ~/.ssh/config, check VPS latency/packet loss/CPU/RAM/disk/systemd services, or diagnose evening peak congestion.
---

# VPS Pulse Agent Skill

VPS Pulse is a zero-dependency Python 3 local telemetry tool (`127.0.0.1` only, no remote agents).
Prefer structured `--json` CLI output or `GET /api/summary` instead of scraping HTML or reading raw `data/history.json`.

## 1. Quick Setup (First Time)

1. Verify Python 3.9+ is available (`python3 --version` on macOS/Linux, `python --version` on Windows).
2. Import existing SSH hosts automatically (never hardcode user IPs into git-tracked files):
   ```bash
   python3 -m vps_pulse init --from-ssh --json
   ```
3. Or preview with synthetic data first:
   ```bash
   python3 -m vps_pulse --demo --no-open
   ```
4. Start the local dashboard server (binds strictly to `127.0.0.1:8765`):
   ```bash
   python3 -m vps_pulse start --port 8765
   ```

## 2. Inspecting VPS Health (Low-Token Workflow)

Choose the lightest command that answers the user's question:

- **Fast check from local history** (milliseconds, no network wait):
  ```bash
  python3 -m vps_pulse status --json
  ```
- **Live real-time probe** (runs ICMP/TCP + SSH right now):
  ```bash
  python3 -m vps_pulse check --json
  # Or target a single node:
  python3 -m vps_pulse check --node <node-id> --json
  ```
- **Evening peak report (21:00–23:00)**:
  ```bash
  python3 -m vps_pulse peak --json
  ```
- **If the server is already running**, query the compact summary endpoint directly:
  ```bash
  curl -s http://127.0.0.1:8765/api/summary
  ```

## 3. Interpreting Results & Troubleshooting

- Check `alerts` first: any node with `loss > 0%`, `avg >= 260ms`, `ssh_ok: false`, inactive `systemd` service, or resource usage `>= 85%` is flagged automatically.
- **If `probe.ok` is `false` on ICMP**: the VPS firewall likely drops ICMP (common on Oracle Cloud / AWS). Switch that node's `probe_mode` to `"tcp"` (port `443` or `22`) in `config.json`.
- **If `remote.ssh_ok` is `false`**: verify passwordless SSH (`ssh -o BatchMode=yes <user>@<host> echo ok`). Never ask the user to put SSH passwords in `config.json`.
- **If `baseline.loss > 0%`**: the issue is likely on the user's local network/ISP rather than the remote VPS.
- **Privacy rule**: Never commit `config.json` or `data/` to git, and mask public IPs if preparing shareable reports unless the user explicitly asks to see them.
