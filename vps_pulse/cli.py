"""CLI entry point for VPS Pulse (human-friendly & AI-ready --json output)."""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any

from . import __version__
from .config import (
    default_config_path,
    default_data_dir,
    discover_ssh_config,
    load_config,
    save_config,
)
from .prober import collect_node, get_local_ip
from .server import PulseEngine, create_server
from .storage import build_summary, generate_demo_bundle, load_history


def _format_human_summary(summary: dict[str, Any]) -> str:
    lines: list[str] = []
    mode_tag = " [DEMO]" if summary.get("demo") else ""
    lines.append(f"VPS Pulse Summary{mode_tag} — {summary.get('node_count', 0)} node(s), {summary.get('alert_count', 0)} alert(s)")
    base = summary.get("baseline")
    if base:
        lines.append(f"Baseline: avg={base.get('avg')} ms, loss={base.get('loss')}% | Local IP: {summary.get('local_ip') or '--'}")
    lines.append("")
    for n in summary.get("nodes", []):
        probe = n.get("probe") or {}
        remote = n.get("remote") or {}
        avg = f"{probe['avg']}ms" if probe.get("avg") is not None else "--"
        loss = f"{probe['loss']}%" if probe.get("loss") is not None else "--"
        cpu = f"{remote['cpu_pct']}%" if remote.get("cpu_pct") is not None else "--"
        mem = f"{remote['mem_pct']}%" if remote.get("mem_pct") is not None else "--"
        disk = f"{remote['disk_pct']}%" if remote.get("disk_pct") is not None else "--"
        lines.append(
            f"[{n['state'].upper():4}] {n['name']} ({n['id']}) | {n['probe_mode'].upper()} {avg} (loss {loss}) | CPU {cpu} MEM {mem} DISK {disk}"
        )
        if remote.get("ssh_ok") is False:
            lines.append(f"       SSH error: {remote.get('error')}")
        if remote.get("services"):
            svc_str = ", ".join(f"{k}={v}" for k, v in remote["services"].items())
            lines.append(f"       Services: {svc_str}")
        if remote.get("isp"):
            isp_str = ", ".join(
                f"{k}:{v.get('avg') if v.get('avg') is not None else '--'}ms/{v.get('loss')}%"
                for k, v in remote["isp"].items()
            )
            lines.append(f"       Return ISP: {isp_str}")
    if summary.get("alerts"):
        lines.append("")
        lines.append("Alerts:")
        for a in summary["alerts"]:
            lines.append(f"  - [{a['severity'].upper()}] {a['node']}: {a['reason']}")
    return "\n".join(lines)


def _cmd_start(args: argparse.Namespace) -> int:
    cfg_path = Path(args.config).expanduser().resolve() if args.config else default_config_path()
    engine = PulseEngine(cfg_path, demo=args.demo)
    engine.start_background_loop()

    server = create_server(engine, host="127.0.0.1", port=args.port)
    url = f"http://127.0.0.1:{args.port}"
    mode_note = " [DEMO MODE]" if args.demo else ""
    print(f"VPS Pulse v{__version__}{mode_note} listening on {url} (127.0.0.1 only, zero VPS agents)")
    if not args.demo and not engine.cfg.get("nodes"):
        print("No nodes configured yet — open the dashboard to import ~/.ssh/config or add a VPS.")

    if not args.no_open:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        engine.stop()
        server.server_close()
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    if args.demo:
        cfg, hist = generate_demo_bundle()
        summary = build_summary(cfg, hist, local_ip="192.0.2.10")
        summary["demo"] = True
    else:
        cfg_path = Path(args.config).expanduser().resolve() if args.config else default_config_path()
        cfg = load_config(cfg_path)
        hist = load_history(default_data_dir(cfg_path) / "history.json", cfg["nodes"])
        summary = build_summary(cfg, hist, local_ip=get_local_ip(cfg.get("bind_ip", "")))
        summary["demo"] = False

    if args.json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    else:
        print(_format_human_summary(summary))
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    if args.demo:
        return _cmd_status(args)

    cfg_path = Path(args.config).expanduser().resolve() if args.config else default_config_path()
    cfg = load_config(cfg_path)
    nodes = cfg.get("nodes", [])
    if args.node:
        nodes = [n for n in nodes if n["id"] == args.node or n["name"] == args.node]
        if not nodes:
            err = {"error": f"Node '{args.node}' not found in {cfg_path}"}
            print(json.dumps(err, ensure_ascii=False) if args.json else err["error"], file=sys.stderr)
            return 1

    if not nodes:
        msg = f"No nodes configured in {cfg_path}. Run 'vps-pulse init --from-ssh' or start the web UI."
        print(json.dumps({"error": msg}, ensure_ascii=False) if args.json else msg, file=sys.stderr)
        return 1

    src_ip = get_local_ip(cfg.get("bind_ip", ""))
    last_net: dict[str, tuple[float, int, int]] = {}
    results: dict[str, Any] = {"nodes": {}, "baseline": [], "last_updated": int(time.time())}
    for n in nodes:
        nid, sample = collect_node(n, cfg.get("isp_targets", []), src_ip, last_net)
        results["nodes"][nid] = [sample]

    sub_cfg = dict(cfg)
    sub_cfg["nodes"] = nodes
    summary = build_summary(sub_cfg, results, local_ip=src_ip)
    summary["demo"] = False
    if args.json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    else:
        print(_format_human_summary(summary))
    return 0


def _cmd_peak(args: argparse.Namespace) -> int:
    if args.demo:
        cfg, hist = generate_demo_bundle()
        summary = build_summary(cfg, hist, local_ip="192.0.2.10")
    else:
        cfg_path = Path(args.config).expanduser().resolve() if args.config else default_config_path()
        cfg = load_config(cfg_path)
        hist = load_history(default_data_dir(cfg_path) / "history.json", cfg["nodes"])
        summary = build_summary(cfg, hist, local_ip=get_local_ip(cfg.get("bind_ip", "")))

    peak_payload = {
        "peak_hours": summary["peak_hours"],
        "nodes": [
            {"id": n["id"], "name": n["name"], "peak": n["peak"]}
            for n in summary["nodes"]
        ],
    }
    if args.json:
        print(json.dumps(peak_payload, indent=2, ensure_ascii=False))
    else:
        ph = peak_payload["peak_hours"]
        print(f"Peak Window ({ph[0]:02d}:00–{ph[1]:02d}:00, last 24h):")
        for n in peak_payload["nodes"]:
            p = n["peak"]
            if not p:
                print(f"  - {n['name']} ({n['id']}): no samples recorded yet")
            else:
                print(
                    f"  - {n['name']} ({n['id']}): avg {p['avg_ms']}ms, max {p['max_ms']}ms, loss {p['avg_loss']}% ({p['count']} samples)"
                )
    return 0


def _cmd_init(args: argparse.Namespace) -> int:
    cfg_path = Path(args.config).expanduser().resolve() if args.config else default_config_path()
    cfg = load_config(cfg_path)
    if args.from_ssh:
        discovered = discover_ssh_config()
        existing_ids = {n["id"] for n in cfg["nodes"]}
        added = 0
        for item in discovered:
            if item["id"] not in existing_ids:
                cfg["nodes"].append(item)
                existing_ids.add(item["id"])
                added += 1
        save_config(cfg_path, cfg)
        out = {"config_path": str(cfg_path), "discovered": len(discovered), "added": added, "total_nodes": len(cfg["nodes"])}
        if args.json:
            print(json.dumps(out, indent=2, ensure_ascii=False))
        else:
            print(f"Saved {cfg_path} (imported {added} new host(s) from ~/.ssh/config, total {len(cfg['nodes'])})")
        return 0

    save_config(cfg_path, cfg)
    print(f"Initialized {cfg_path}. Run 'vps-pulse' to open the setup wizard in your browser.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vps-pulse",
        description="Zero-agent, zero-open-port, 100% local VPS telemetry dashboard & CLI.",
    )
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("-c", "--config", help="Path to config.json (default: ./config.json)")
    parser.add_argument("-p", "--port", type=int, default=8765, help="Local HTTP port (default: 8765)")
    parser.add_argument("--demo", action="store_true", help="Run with synthetic demo telemetry data")
    parser.add_argument("--no-open", action="store_true", help="Do not automatically open the browser")

    sub = parser.add_subparsers(dest="command")

    p_start = sub.add_parser("start", help="Start the local dashboard server (default)")
    p_start.add_argument("-c", "--config", help="Path to config.json")
    p_start.add_argument("-p", "--port", type=int, default=8765, help="Local HTTP port (default: 8765)")
    p_start.add_argument("--demo", action="store_true", help="Run with synthetic demo telemetry data")
    p_start.add_argument("--no-open", action="store_true", help="Do not automatically open the browser")

    p_status = sub.add_parser("status", help="Print compact summary from local history (AI-friendly)")
    p_status.add_argument("-c", "--config", help="Path to config.json")
    p_status.add_argument("--demo", action="store_true", help="Use synthetic demo data")
    p_status.add_argument("--json", action="store_true", help="Output structured JSON")

    p_check = sub.add_parser("check", help="Run a live one-shot probe across configured nodes")
    p_check.add_argument("-c", "--config", help="Path to config.json")
    p_check.add_argument("--node", help="Only probe a specific node ID or name")
    p_check.add_argument("--demo", action="store_true", help="Use synthetic demo data")
    p_check.add_argument("--json", action="store_true", help="Output structured JSON")

    p_peak = sub.add_parser("peak", help="Show recent peak-hour (21:00-23:00) latency summary")
    p_peak.add_argument("-c", "--config", help="Path to config.json")
    p_peak.add_argument("--demo", action="store_true", help="Use synthetic demo data")
    p_peak.add_argument("--json", action="store_true", help="Output structured JSON")

    p_init = sub.add_parser("init", help="Create config.json (optionally import from ~/.ssh/config)")
    p_init.add_argument("-c", "--config", help="Path to config.json")
    p_init.add_argument("--from-ssh", action="store_true", help="Import hosts from ~/.ssh/config")
    p_init.add_argument("--json", action="store_true", help="Output structured JSON")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cmd = args.command or "start"
    if cmd == "start":
        return _cmd_start(args)
    if cmd == "status":
        return _cmd_status(args)
    if cmd == "check":
        return _cmd_check(args)
    if cmd == "peak":
        return _cmd_peak(args)
    if cmd == "init":
        return _cmd_init(args)
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
