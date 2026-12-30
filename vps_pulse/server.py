"""Local-only HTTP server and background telemetry collector."""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .config import (
    ISP_PRESETS,
    default_data_dir,
    discover_ssh_config,
    load_config,
    save_config,
)
from .prober import collect_node, get_local_ip, ping_host
from .storage import (
    build_summary,
    compute_peak_summary,
    generate_demo_bundle,
    load_history,
    save_history,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"


class PulseEngine:
    """Thread-safe runtime state holding config, telemetry history, and collector."""

    def __init__(self, config_path: Path, demo: bool = False) -> None:
        self.config_path = config_path
        self.demo = demo
        self.data_dir = default_data_dir(config_path)
        self.history_file = self.data_dir / "history.json"
        self.lock = threading.Lock()
        self.last_net: dict[str, tuple[float, int, int]] = {}
        self.collecting = False
        self._stop_event = threading.Event()

        if self.demo:
            self.cfg, self.history = generate_demo_bundle()
        else:
            self.cfg = load_config(self.config_path)
            self.history = load_history(self.history_file, self.cfg["nodes"])

    def reload_config(self, new_cfg: dict[str, Any]) -> dict[str, Any]:
        if self.demo:
            raise PermissionError("Cannot modify config in demo mode")
        saved = save_config(self.config_path, new_cfg)
        with self.lock:
            self.cfg = saved
            for n in saved["nodes"]:
                self.history["nodes"].setdefault(n["id"], [])
        return saved

    def collect_once(self) -> None:
        if self.demo:
            # Refresh demo timestamps slightly so manual refresh feels alive
            with self.lock:
                self.history["last_updated"] = int(time.time())
            return

        with self.lock:
            if self.collecting:
                return
            self.collecting = True
            cfg_snapshot = json.loads(json.dumps(self.cfg))

        try:
            nodes = cfg_snapshot.get("nodes", [])
            isp_targets = cfg_snapshot.get("isp_targets", [])
            baseline_target = cfg_snapshot.get("baseline_target", {"label": "Cloudflare DNS", "host": "1.1.1.1"})
            bind_ip = cfg_snapshot.get("bind_ip", "")
            max_samples = int(cfg_snapshot.get("max_samples", 720))

            src_ip = get_local_ip(bind_ip)
            workers = max(2, min(8, len(nodes) + 1))
            with ThreadPoolExecutor(max_workers=workers) as ex:
                base_future = ex.submit(ping_host, baseline_target["host"], src_ip, 4)
                node_futures = [
                    ex.submit(collect_node, n, isp_targets, src_ip, self.last_net) for n in nodes
                ]
                base_res = base_future.result()
                node_results = [f.result() for f in node_futures]

            now_ts = int(time.time())
            with self.lock:
                self.history["baseline"].append(
                    {"ts": now_ts, "avg": base_res.get("avg"), "loss": base_res.get("loss")}
                )
                self.history["baseline"] = self.history["baseline"][-max_samples:]
                for nid, sample in node_results:
                    self.history["nodes"].setdefault(nid, []).append(sample)
                    self.history["nodes"][nid] = self.history["nodes"][nid][-max_samples:]
                self.history["last_updated"] = now_ts
                save_history(self.history_file, self.history)
        finally:
            with self.lock:
                self.collecting = False

    def start_background_loop(self) -> threading.Thread:
        def _loop() -> None:
            while not self._stop_event.is_set():
                try:
                    if self.cfg.get("nodes") or self.demo:
                        self.collect_once()
                except Exception:
                    pass
                interval = int(self.cfg.get("poll_interval", 60))
                self._stop_event.wait(max(10, interval))

        thread = threading.Thread(target=_loop, daemon=True)
        thread.start()
        return thread

    def stop(self) -> None:
        self._stop_event.set()

    def build_status_payload(self) -> dict[str, Any]:
        with self.lock:
            cfg = self.cfg
            nodes = cfg.get("nodes", [])
            isp_targets = cfg.get("isp_targets", [])
            peak_hours = cfg.get("peak_hours", [21, 23])
            local_ip = "192.0.2.10" if self.demo else get_local_ip(cfg.get("bind_ip", ""))
            return {
                "demo": self.demo,
                "last_updated": self.history.get("last_updated"),
                "collecting": self.collecting,
                "poll_interval": cfg.get("poll_interval", 60),
                "peak_hours": peak_hours,
                "local_ip": local_ip,
                "baseline_label": cfg.get("baseline_target", {}).get("label", "Baseline"),
                "isp_meta": [
                    {
                        "key": t["key"],
                        "label": t["label"],
                        "label_en": t.get("label_en", t["label"]),
                    }
                    for t in isp_targets
                ],
                "baseline": self.history.get("baseline", [])[-60:],
                "nodes": [
                    {
                        "meta": {
                            "id": n["id"],
                            "name": n["name"],
                            "subtitle": n.get("subtitle", ""),
                            "host": n.get("host") or n.get("ssh_host", ""),
                            "probe_mode": n.get("probe_mode", "icmp"),
                            "port": n.get("port", 443),
                            "quota_gb": n.get("quota_gb", 0),
                            "ssh_enabled": n.get("ssh_enabled", True),
                        },
                        "samples": self.history.get("nodes", {}).get(n["id"], [])[-180:],
                        "all_count": len(self.history.get("nodes", {}).get(n["id"], [])),
                    }
                    for n in nodes
                ],
                "peak_summary": compute_peak_summary(self.history, nodes, isp_targets, peak_hours),
            }

    def build_summary_payload(self) -> dict[str, Any]:
        with self.lock:
            local_ip = "192.0.2.10" if self.demo else get_local_ip(self.cfg.get("bind_ip", ""))
            summary = build_summary(self.cfg, self.history, local_ip=local_ip)
            summary["demo"] = self.demo
            return summary


def make_handler(engine: PulseEngine) -> type[BaseHTTPRequestHandler]:
    index_file = STATIC_DIR / "index.html"

    class PulseHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, payload: Any, status: int = 200) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, html_bytes: bytes, status: int = 200) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(html_bytes)))
            self.end_headers()
            self.wfile.write(html_bytes)

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path == "/api/status":
                self._send_json(engine.build_status_payload())
                return
            if path == "/api/summary":
                self._send_json(engine.build_summary_payload())
                return
            if path == "/api/config":
                with engine.lock:
                    self._send_json(
                        {
                            "demo": engine.demo,
                            "config": engine.cfg,
                            "isp_presets": ISP_PRESETS,
                        }
                    )
                return
            if path == "/api/ssh-hosts":
                hosts = [] if engine.demo else discover_ssh_config()
                self._send_json({"hosts": hosts})
                return
            if path in ("/", "/index.html"):
                self._send_html(index_file.read_bytes())
                return
            self._send_json({"error": "Not found"}, status=404)

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path == "/api/refresh":
                threading.Thread(target=engine.collect_once, daemon=True).start()
                self._send_json({"ok": True})
                return
            if path == "/api/config":
                if engine.demo:
                    self._send_json({"error": "Read-only in demo mode"}, status=403)
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    raw = self.rfile.read(min(length, 1_048_576)).decode("utf-8")
                    body = json.loads(raw)
                    saved = engine.reload_config(body)
                    threading.Thread(target=engine.collect_once, daemon=True).start()
                    self._send_json({"ok": True, "config": saved})
                except Exception as exc:
                    self._send_json({"error": str(exc)}, status=400)
                return
            self._send_json({"error": "Not found"}, status=404)

    return PulseHandler


def create_server(engine: PulseEngine, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(engine))
