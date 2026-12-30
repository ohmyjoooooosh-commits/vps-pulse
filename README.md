# VPS Pulse

**Zero-agent, zero-open-port, 100% local VPS telemetry dashboard & AI-ready CLI.**

Runs on **Windows 10/11**, **macOS**, and **Linux** using only the Python 3 standard library (`0` third-party dependencies). Never installs anything on your remote servers and strictly binds to `127.0.0.1`.

---

## Why VPS Pulse?

Most VPS monitors (Nezha, ServerStatus, Beszel, etc.) require a public server, reverse proxy, and an agent daemon installed on every VPS. **VPS Pulse** takes the opposite approach:

- **Zero VPS Agents & Zero Open Ports**: Reuses your existing local SSH key login (`~/.ssh/config`) to sample CPU, memory, disk, traffic, systemd services, and return-route latency.
- **Native Windows / macOS / Linux Support**:
  - Cross-platform ICMP & pure-Python TCP latency prober (locale-independent Windows `ping.exe` parser — works on Chinese, English, Japanese, and other Windows locales).
  - Automatic SSH `ControlMaster` multiplexing on macOS/Linux, graceful fallback on Windows OpenSSH, and `stdin` script streaming with zero console popup flicker.
- **Built-in Web Setup Wizard**: First launch lets you scan `~/.ssh/config` and import hosts in one click, or manage nodes right in the browser.
- **Peak-Hour Replay & One-Click IP Masking**: Compare live latency vs. evening peak (`21:00–23:00`) and blur all IPs with one click before taking screenshots.
- **AI-Ready Out of the Box (No MCP Boilerplate Needed)**: Ships with `SKILL.md`, structured `--json` CLI commands, and `GET /api/summary` so Claude Code, Cursor, Codex, Antigravity, or any terminal AI agent can deploy and inspect your VPS fleet immediately.

---

## Quick Start

Requires **Python 3.9+** (no `pip install` of third-party packages required).

### 1. Try Demo Mode Instantly (No VPS Needed)

```bash
git clone https://github.com/ohmyjoooooosh-commits/vps-pulse.git
cd vps-pulse
python3 -m vps_pulse --demo
```

*(On Windows PowerShell / CMD, use `python -m vps_pulse --demo`.)*

### 2. Monitor Your Own VPS

```bash
# Option A: Start dashboard and import ~/.ssh/config in the browser
python3 -m vps_pulse

# Option B: Auto-import ~/.ssh/config from CLI, then start
python3 -m vps_pulse init --from-ssh
python3 -m vps_pulse
```

Or install globally as a CLI command:

```bash
pip install -e .
vps-pulse
```

**One-click desktop launchers**:
- **Windows**: Double-click `scripts/start-windows.bat`
- **macOS**: Double-click `scripts/start-macos.command`

---

## Hand It Directly to Your AI Agent

Paste this prompt into **Claude Code / Cursor / Codex / Antigravity**:

> Clone `https://github.com/ohmyjoooooosh-commits/vps-pulse`, read its `SKILL.md`, import my VPS hosts from `~/.ssh/config`, start the local dashboard, and give me a health report on latency, packet loss, and services.

### AI-Friendly CLI & Local API

```bash
# Compact JSON summary from local history (low token usage)
python3 -m vps_pulse status --json

# Live one-shot probe across all nodes (or a single node)
python3 -m vps_pulse check --json
python3 -m vps_pulse check --node us-west-1 --json

# Evening peak (21:00–23:00) summary
python3 -m vps_pulse peak --json
```

When the dashboard server is running on `127.0.0.1:8765`:
- `GET http://127.0.0.1:8765/api/summary` — Compact JSON telemetry + automatic `alerts` array.
- `GET http://127.0.0.1:8765/api/status` — Full time-series payload used by the dashboard.
- `POST http://127.0.0.1:8765/api/refresh` — Trigger an immediate probe cycle.

---

## Configuration (`config.json`)

Copy `config.example.json` to `config.json` (or edit via the ⚙️ button in the web UI). `config.json` and `data/` are gitignored by default so your private server IPs never leak.

| Field | Description |
| :--- | :--- |
| `poll_interval` | Sampling interval in seconds (default `60`). |
| `peak_hours` | Local hour window for peak summary, e.g. `[21, 23]`. |
| `isp_preset` | Return-route probe targets: `cn-tri`, `cn-north`, `global`, or custom `isp_targets`. |
| `bind_ip` | Optional local source IPv4 to bind (useful when bypassing a local VPN/TUN adapter). |
| `nodes[].probe_mode` | `icmp` (native ping) or `tcp` (pure-Python TCP handshake, ideal when ICMP is blocked). |
| `nodes[].ssh_enabled` | Set `false` for pure latency monitoring without SSH access. |
| `nodes[].check_services` | List of `systemd` unit names to check (`systemctl is-active`). |

---

## Windows SSH Key Setup Tip

Windows 10/11 includes OpenSSH by default (`ssh.exe`). If your VPS still asks for a password, copy your public key once from PowerShell:

```powershell
# Generate a key if you don't have one yet
ssh-keygen -t ed25519

# Copy public key to your VPS
type $env:USERPROFILE\.ssh\id_ed25519.pub | ssh root@YOUR_VPS_IP "mkdir -p ~/.ssh && chmod 700 ~/.ssh && cat >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys"
```

After that, `ssh -o BatchMode=yes root@YOUR_VPS_IP` succeeds without prompts and VPS Pulse works automatically.

---

## Security & Privacy

- Binds strictly to `127.0.0.1` (never exposed to LAN or public internet).
- Installs zero scripts, daemons, or open ports on remote VPS instances.
- Remote SSH uses `BatchMode=yes` and `StrictHostKeyChecking=accept-new` by default.
- Never stores passwords; relies exclusively on standard OpenSSH key authentication.

---

## License

[MIT](LICENSE)
