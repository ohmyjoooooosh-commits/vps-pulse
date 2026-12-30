"""Unit & integration tests for VPS Pulse (cross-platform parsers, config, API, CLI)."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path

from vps_pulse.cli import main as cli_main
from vps_pulse.config import discover_ssh_config, load_config, normalize_config, save_config
from vps_pulse.prober import (
    parse_posix_ping_output,
    parse_remote_output,
    parse_windows_ping_output,
)
from vps_pulse.server import PulseEngine, create_server
from vps_pulse.storage import build_summary, generate_demo_bundle


class TestCrossPlatformParsers(unittest.TestCase):
    def test_windows_ping_english(self) -> None:
        sample = """
Pinging 203.0.113.10 with 32 bytes of data:
Reply from 203.0.113.10: bytes=32 time=152ms TTL=54
Reply from 203.0.113.10: bytes=32 time=154ms TTL=54
Request timed out.
Reply from 203.0.113.10: bytes=32 time=156ms TTL=54
"""
        res = parse_windows_ping_output(sample, expected_count=4)
        self.assertTrue(res["ok"])
        self.assertEqual(res["loss"], 25.0)
        self.assertEqual(res["min"], 152.0)
        self.assertEqual(res["avg"], 154.0)
        self.assertEqual(res["max"], 156.0)

    def test_windows_ping_chinese_and_sub_ms(self) -> None:
        sample = """
正在 Ping 192.168.1.1 具有 32 字节的数据:
来自 192.168.1.1 的回复: 字节=32 时间<1ms TTL=64
来自 192.168.1.1 的回复: 字节=32 时间=2ms TTL=64
来自 192.168.1.1 的回复: 字节=32 时间=1ms TTL=64
来自 192.168.1.1 的回复: 字节=32 时间<1ms TTL=64
"""
        res = parse_windows_ping_output(sample, expected_count=4)
        self.assertTrue(res["ok"])
        self.assertEqual(res["loss"], 0.0)
        self.assertEqual(res["min"], 0.5)
        self.assertEqual(res["max"], 2.0)
        self.assertEqual(res["avg"], 1.0)

    def test_windows_ping_all_timeout(self) -> None:
        sample = "Request timed out.\nRequest timed out.\n"
        res = parse_windows_ping_output(sample, expected_count=4)
        self.assertFalse(res["ok"])
        self.assertEqual(res["loss"], 100.0)
        self.assertIsNone(res["avg"])

    def test_posix_ping_macos_and_linux(self) -> None:
        mac_out = (
            "PING 1.1.1.1 (1.1.1.1): 56 data bytes\n"
            "6 packets transmitted, 6 packets received, 0.0% packet loss\n"
            "round-trip min/avg/max/stddev = 14.200/15.100/16.800/0.850 ms\n"
        )
        res_mac = parse_posix_ping_output(mac_out)
        self.assertTrue(res_mac["ok"])
        self.assertEqual(res_mac["avg"], 15.1)
        self.assertEqual(res_mac["sd"], 0.85)

        linux_out = (
            "6 packets transmitted, 5 received, 16.6667% packet loss, time 1005ms\n"
            "rtt min/avg/max/mdev = 140.1/145.5/151.2/3.42 ms\n"
        )
        res_linux = parse_posix_ping_output(linux_out)
        self.assertTrue(res_linux["ok"])
        self.assertEqual(res_linux["loss"], 16.7)
        self.assertEqual(res_linux["avg"], 145.5)

    def test_remote_ssh_output_parser(self) -> None:
        stdout = "\n".join(
            [
                "UPTIME:72000.5",
                "CORES:2",
                "LOAD:0.15",
                "MEM:2097152 1048576",
                "DISK:20971520 5242880",
                "NET:1000000 500000",
                "CPU1:cpu 100 0 50 850 0 0 0 0",
                "CPU2:cpu 120 0 60 920 0 0 0 0",
                "SVC_nginx:active",
                "SVC_caddy:inactive",
                "ISP_ct:4 packets transmitted, 4 received, 0% packet loss rtt min/avg/max/mdev = 148.0/150.5/152.0/1.2 ms",
            ]
        )
        last_net: dict[str, tuple[float, int, int]] = {}
        data = parse_remote_output(stdout, "n1", last_net)
        self.assertTrue(data["ssh_ok"])
        self.assertEqual(data["uptime_h"], 20.0)
        self.assertEqual(data["cores"], 2)
        self.assertEqual(data["mem_pct"], 50.0)
        self.assertEqual(data["disk_pct"], 25.0)
        self.assertEqual(data["cpu_pct"], 30.0)
        self.assertEqual(data["services"], {"nginx": "active", "caddy": "inactive"})
        self.assertEqual(data["isp"]["ct"], {"loss": 0.0, "avg": 150.5})


class TestConfigAndDiscovery(unittest.TestCase):
    def test_discover_ssh_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ssh_cfg = Path(tmp) / "config"
            ssh_cfg.write_text(
                "\n".join(
                    [
                        "Host *",
                        "  ServerAliveInterval 60",
                        "",
                        "Host demo-box",
                        "  HostName 203.0.113.55",
                        "  User ubuntu",
                        "  Port 2222",
                        "  IdentityFile ~/.ssh/id_ed25519",
                        "",
                        "Host github.com",
                        "  HostName github.com",
                    ]
                ),
                encoding="utf-8",
            )
            found = discover_ssh_config(ssh_cfg)
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0]["id"], "demo-box")
            self.assertEqual(found[0]["host"], "203.0.113.55")
            self.assertEqual(found[0]["ssh_user"], "ubuntu")
            self.assertEqual(found[0]["ssh_port"], 2222)

    def test_config_roundtrip_and_sanitization(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            saved = save_config(
                cfg_path,
                {
                    "poll_interval": 30,
                    "nodes": [
                        {
                            "name": "My Box",
                            "host": "198.51.100.7",
                            "check_services": ["nginx", "bad;rm -rf /"],
                        }
                    ],
                },
            )
            self.assertEqual(saved["poll_interval"], 30)
            self.assertEqual(saved["nodes"][0]["check_services"], ["nginx"])
            reloaded = load_config(cfg_path)
            self.assertEqual(reloaded["nodes"][0]["id"], "my-box")


class TestServerAndCLI(unittest.TestCase):
    def test_demo_http_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            engine = PulseEngine(Path(tmp) / "config.json", demo=True)
            srv = create_server(engine, host="127.0.0.1", port=0)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                base = f"http://127.0.0.1:{port}"
                with urllib.request.urlopen(f"{base}/") as r:
                    html = r.read().decode("utf-8")
                    self.assertEqual(r.status, 200)
                    self.assertIn("VPS Pulse", html)

                with urllib.request.urlopen(f"{base}/api/status") as r:
                    status = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(status["demo"])
                    self.assertEqual(len(status["nodes"]), 2)

                with urllib.request.urlopen(f"{base}/api/summary") as r:
                    summary = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(summary["node_count"], 2)
                    self.assertIn("alerts", summary)
            finally:
                srv.shutdown()
                srv.server_close()
                t.join(timeout=2)

    def test_demo_summary_and_cli(self) -> None:
        cfg, hist = generate_demo_bundle()
        summary = build_summary(cfg, hist, local_ip="192.0.2.10")
        self.assertEqual(summary["node_count"], 2)
        self.assertEqual(cli_main(["status", "--demo", "--json"]), 0)
        self.assertEqual(cli_main(["peak", "--demo", "--json"]), 0)


if __name__ == "__main__":
    unittest.main()
