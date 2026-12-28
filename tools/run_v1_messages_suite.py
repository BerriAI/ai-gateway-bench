"""Run the reproducible /v1/messages benchmark suite across shipped gateway images.

Starts one Docker container at a time on --network host against the local Rust
mock-upstream (127.0.0.1:9000), collects concurrency sweep, streaming TTFT,
30-turn coding-agent session overhead, CPU/RSS, and cost efficiency, and writes
committed CSVs under results/.
"""

from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "results"
LOAD_PROBE = ROOT / "target" / "release" / "load-probe"
PYTHON = sys.executable

MASTER_KEY = "sk-gwbench-0123456789abcdef0123456789abcdef"
CONCURRENCIES = (1, 4, 8, 16, 32, 64)
SWEEP_COUNT = 1000
TTFT_COUNT = 60
TTFT_CONCURRENCY = 16
VCPU_COST_PER_HOUR = 0.04
GB_COST_PER_HOUR = 0.005


@dataclass(frozen=True)
class GatewaySpec:
    key: str
    label: str
    image: str
    url: str
    model: str
    headers: dict[str, str] = field(default_factory=dict)
    docker_args: tuple[str, ...] = ()
    ready_url: str = ""


def _prepare_bifrost_dir(app_dir: Path) -> Path:
    app_dir.mkdir(parents=True, exist_ok=True)
    cfg = {
        "providers": {
            "anthropic": {
                "keys": [
                    {"name": "mock-key", "value": "dummy", "models": ["*"], "weight": 1.0}
                ],
                "network_config": {
                    "base_url": "http://127.0.0.1:9000",
                    "default_request_timeout_in_seconds": 60,
                },
            }
        },
        "config_store": {"enabled": False},
    }
    (app_dir / "config.json").write_text(json.dumps(cfg, indent=2) + "\n")
    return app_dir


def _specs(bifrost_dir: Path) -> list[GatewaySpec]:
    _prepare_bifrost_dir(bifrost_dir)
    rust_cfg = str(ROOT / "gateways" / "litellm-rust" / "config.yaml")
    py_cfg = str(ROOT / "gateways" / "litellm-python" / "config.yaml")
    return [
        GatewaySpec(
            key="direct",
            label="Direct mock",
            image="local",
            url="http://127.0.0.1:9000/v1/messages",
            model="mock",
            ready_url="http://127.0.0.1:9000/health",
        ),
        GatewaySpec(
            key="litellm-rust",
            label="LiteLLM (Rust)",
            image="ghcr.io/berriai/litellm:v1.115.1",
            url="http://127.0.0.1:8101/v1/messages",
            model="anthropic/mock",
            headers={"Authorization": f"Bearer {MASTER_KEY}"},
            docker_args=(
                "--entrypoint",
                "/app/.venv/bin/litellm-gateway",
                "-e",
                f"LITELLM_MASTER_KEY={MASTER_KEY}",
                "-e",
                "LITELLM_CONFIG=/app/config.yaml",
                "-e",
                "PORT=8101",
                "-v",
                f"{rust_cfg}:/app/config.yaml:ro",
                "ghcr.io/berriai/litellm:v1.115.1",
            ),
        ),
        GatewaySpec(
            key="bifrost",
            label="Bifrost",
            image="maximhq/bifrost:v2.9.2",
            url="http://127.0.0.1:8103/anthropic/v1/messages",
            model="anthropic/mock",
            docker_args=(
                "-e",
                "APP_PORT=8103",
                "-v",
                f"{bifrost_dir}:/app/data",
                "maximhq/bifrost:v2.9.2",
            ),
        ),
        GatewaySpec(
            key="gomodel",
            label="GoModel",
            image="enterpilot/gomodel:0.2.15",
            url="http://127.0.0.1:8105/v1/messages",
            model="mock",
            docker_args=(
                "-e",
                "PORT=8105",
                "-e",
                "ANTHROPIC_API_KEY=dummy",
                "-e",
                "ANTHROPIC_BASE_URL=http://127.0.0.1:9000/v1",
                "-e",
                "LOGGING_ENABLED=false",
                "-e",
                "USAGE_ENABLED=false",
                "-e",
                "METRICS_ENABLED=false",
                "-e",
                "RETRY_MAX_RETRIES=0",
                "-e",
                "CIRCUIT_BREAKER_ENABLED=false",
                "-e",
                "MODEL_LIST_URL=off",
                "enterpilot/gomodel:0.2.15",
            ),
        ),
        GatewaySpec(
            key="portkey",
            label="Portkey",
            image="portkeyai/gateway:1.15.2",
            url="http://127.0.0.1:8787/v1/messages",
            model="mock",
            headers={
                "x-portkey-provider": "anthropic",
                "x-portkey-custom-host": "http://127.0.0.1:9000/v1",
                "x-api-key": "dummy",
            },
            docker_args=("portkeyai/gateway:1.15.2",),
        ),
        GatewaySpec(
            key="litellm-python",
            label="LiteLLM (Python)",
            image="ghcr.io/berriai/litellm:v1.115.1",
            url="http://127.0.0.1:8102/v1/messages",
            model="anthropic/mock",
            headers={"Authorization": f"Bearer {MASTER_KEY}"},
            docker_args=(
                "-e",
                "LITELLM_RUST_FIRST=0",
                "-e",
                f"LITELLM_MASTER_KEY={MASTER_KEY}",
                "-v",
                f"{py_cfg}:/app/config.yaml:ro",
                "ghcr.io/berriai/litellm:v1.115.1",
                "--config",
                "/app/config.yaml",
                "--port",
                "8102",
            ),
        ),
    ]


def _start_container(spec: GatewaySpec) -> str | None:
    if spec.key == "direct":
        return None
    name = f"bench-{spec.key}"
    subprocess.run(["docker", "rm", "-f", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    cmd = ["docker", "run", "-d", "--name", name, "--network", "host", *spec.docker_args]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)
    deadline = time.monotonic() + 45
    payload = {
        "model": spec.model,
        "max_tokens": 16,
        "stream": False,
        "messages": [{"role": "user", "content": "ready"}],
    }
    with httpx.Client(timeout=5) as client:
        while time.monotonic() < deadline:
            try:
                resp = client.post(spec.url, json=payload, headers=spec.headers)
                if resp.status_code == 200:
                    return name
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
    logs = subprocess.run(["docker", "logs", "--tail", "30", name], capture_output=True, text=True)
    raise RuntimeError(f"{spec.key} failed to become ready:\n{logs.stdout}\n{logs.stderr}")


def _stop_container(name: str | None) -> None:
    if name:
        subprocess.run(["docker", "rm", "-f", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _parse_mem_mb(raw: str) -> float:
    part = raw.split("/")[0].strip()
    for suffix, factor in (("GiB", 1024.0), ("MiB", 1.0), ("KiB", 1.0 / 1024.0), ("GB", 1000.0), ("MB", 1.0), ("kB", 0.001)):
        if part.endswith(suffix):
            return float(part[: -len(suffix)]) * factor
    return 0.0


class ContainerSampler:
    def __init__(self, container_name: str | None) -> None:
        self.name = container_name
        self.stop_event = threading.Event()
        self.cpu_samples: list[float] = []
        self.mem_samples: list[float] = []
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if not self.name:
            return
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self.stop_event.is_set():
            proc = subprocess.run(
                ["docker", "stats", "--no-stream", "--format", "{{.CPUPerc}}|{{.MemUsage}}", self.name],
                capture_output=True,
                text=True,
            )
            line = proc.stdout.strip()
            if "|" in line:
                cpu_str, mem_str = line.split("|", 1)
                try:
                    self.cpu_samples.append(float(cpu_str.strip().rstrip("%")))
                    self.mem_samples.append(_parse_mem_mb(mem_str))
                except ValueError:
                    pass
            self.stop_event.wait(0.25)

    def stop(self) -> tuple[float, float]:
        self.stop_event.set()
        if self._thread:
            self._thread.join(timeout=5)
        avg_cpu = sum(self.cpu_samples) / len(self.cpu_samples) if self.cpu_samples else 0.0
        peak_mem = max(self.mem_samples) if self.mem_samples else 0.0
        return round(avg_cpu, 3), round(peak_mem, 3)


def _header_args(headers: dict[str, str]) -> list[str]:
    args: list[str] = []
    for k, v in headers.items():
        args.extend(["--header", f"{k}: {v}"])
    return args


def _run_load_probe(spec: GatewaySpec, concurrency: int, count: int, out_path: Path) -> dict[str, Any]:
    cmd = [
        str(LOAD_PROBE),
        "--label",
        f"{spec.key}-c{concurrency}",
        "--url",
        spec.url,
        "--model",
        spec.model,
        "--count",
        str(count),
        "--concurrency",
        str(concurrency),
        "--output",
        str(out_path),
        *_header_args(spec.headers),
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)
    return json.loads(out_path.read_text())


def _run_ttft(spec: GatewaySpec, out_path: Path) -> dict[str, Any]:
    cmd = [
        PYTHON,
        str(ROOT / "tools" / "run_http_bench.py"),
        "--label",
        f"{spec.key}-stream",
        "--url",
        spec.url,
        "--endpoint",
        "anthropic",
        "--model",
        spec.model,
        "--count",
        str(TTFT_COUNT),
        "--concurrency",
        str(TTFT_CONCURRENCY),
        "--stream",
        "--output",
        str(out_path),
        *_header_args(spec.headers),
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)
    return json.loads(out_path.read_text())


def _run_session(spec: GatewaySpec, profile: str, stream: bool, out_path: Path) -> dict[str, Any]:
    cmd = [
        PYTHON,
        str(ROOT / "agents" / "session_runner.py"),
        "--profile",
        profile,
        "--url",
        spec.url,
        "--model",
        spec.model,
        "--output",
        str(out_path),
        *_header_args(spec.headers),
    ]
    if not stream:
        cmd.append("--non-stream")
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)
    return json.loads(out_path.read_text())


def _write_csv(name: str, rows: list[dict[str, Any]]) -> None:
    path = RESULTS / name
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    RESULTS.mkdir(parents=True, exist_ok=True)
    raw: dict[str, dict[str, Any]] = {}

    with tempfile.TemporaryDirectory(prefix="gwbench-suite-bifrost-") as bifrost_tmp:
        for spec in _specs(Path(bifrost_tmp)):
            print(f"=== Benchmarking {spec.key} ({spec.image}) ===", flush=True)
            container = _start_container(spec)
            try:
                # Warmup
                _run_load_probe(spec, 8, 100, Path(f"/tmp/warmup_{spec.key}.json"))

                # Concurrency sweep + resource sampling
                sweep: dict[int, dict[str, Any]] = {}
                sampler = ContainerSampler(container)
                sampler.start()
                for c in CONCURRENCIES:
                    out = RESULTS / f"v1115_{spec.key}_c{c}.json"
                    res = _run_load_probe(spec, c, SWEEP_COUNT, out)
                    sweep[c] = res
                    print(
                        f"  c={c:2d}: p50={res['latency_p50_ms']:.2f}ms  p99={res['latency_p99_ms']:.2f}ms  "
                        f"rps={res['rps']:.1f}  errs={len(res['errors'])}",
                        flush=True,
                    )
                avg_cpu_pct, peak_rss_mb = sampler.stop()
                print(f"  resources: avg_cpu={avg_cpu_pct:.1f}%  peak_rss={peak_rss_mb:.1f} MiB", flush=True)

                # Streaming TTFT
                ttft = _run_ttft(spec, RESULTS / f"v1115_{spec.key}_ttft.json")
                ttft_p50 = ttft["ttft_ms"]["p50"]
                ttft_p99 = ttft["ttft_ms"]["p99"]
                ttft_samples = ttft["ttft_ms"].get("samples", 0 if ttft_p50 is None else ttft["count"])
                p50_str = f"{ttft_p50:.2f}ms" if ttft_p50 is not None else "n/a"
                p99_str = f"{ttft_p99:.2f}ms" if ttft_p99 is not None else "n/a"
                print(
                    f"  stream TTFT: p50={p50_str}  p99={p99_str}  "
                    f"samples={ttft_samples}/{ttft['count']}  errs={len(ttft['errors'])}",
                    flush=True,
                )

                # Coding-agent 30-turn sessions (streaming + non-streaming)
                claude_stream = _run_session(spec, "claude_code", True, RESULTS / f"v1115_{spec.key}_claude_stream.json")
                codex_stream = _run_session(spec, "codex", True, RESULTS / f"v1115_{spec.key}_codex_stream.json")
                claude_ns = _run_session(spec, "claude_code", False, RESULTS / f"v1115_{spec.key}_claude_ns.json")
                codex_ns = _run_session(spec, "codex", False, RESULTS / f"v1115_{spec.key}_codex_ns.json")
                print(
                    f"  sessions (stream): claude={claude_stream['total_wall_time_ms']:.0f}ms "
                    f"(bad_tools={len(claude_stream['invalid_tool_turns'])}, errs={len(claude_stream['errors'])})  "
                    f"codex={codex_stream['total_wall_time_ms']:.0f}ms",
                    flush=True,
                )

                raw[spec.key] = {
                    "image": spec.image,
                    "sweep": sweep,
                    "avg_cpu_percent": avg_cpu_pct,
                    "peak_rss_mb": peak_rss_mb,
                    "ttft": ttft,
                    "claude_stream": claude_stream,
                    "codex_stream": codex_stream,
                    "claude_ns": claude_ns,
                    "codex_ns": codex_ns,
                }
            finally:
                _stop_container(container)

    # Derive committed CSVs against direct baseline
    direct = raw["direct"]
    direct_c1_p99 = direct["sweep"][1]["latency_p99_ms"]
    retained_c = [
        c for c in CONCURRENCIES if direct["sweep"][c]["latency_p99_ms"] <= direct_c1_p99 * 2.5
    ]
    print(f"Retained concurrencies (direct p99 <= 2.5x c=1): {retained_c}", flush=True)

    gateways = [k for k in raw if k != "direct"]

    def _ttft_valid(t: dict[str, Any]) -> bool:
        samples = t["ttft_ms"].get("samples", 0 if t["ttft_ms"]["p50"] is None else t["count"])
        return (
            len(t["errors"]) == 0
            and t["ttft_ms"]["p50"] is not None
            and t["ttft_ms"]["p99"] is not None
            and samples == t["count"]
        )

    out_dir = RESULTS / "v1115"
    out_dir.mkdir(parents=True, exist_ok=True)
    if not _ttft_valid(direct["ttft"]):
        raise RuntimeError(f"Direct baseline streaming TTFT invalid: {direct['ttft']}")
    base_ttft_p50 = direct["ttft"]["ttft_ms"]["p50"]
    base_ttft_p99 = direct["ttft"]["ttft_ms"]["p99"]

    ttft_rows = []
    for gw in gateways:
        t = raw[gw]["ttft"]
        valid = _ttft_valid(t)
        ttft_rows.append(
            {
                "gateway": gw,
                "image": raw[gw]["image"],
                "available": str(valid),
                "p50_ttft_ms": round(t["ttft_ms"]["p50"], 3) if valid else "",
                "p99_ttft_ms": round(t["ttft_ms"]["p99"], 3) if valid else "",
                "p50_added_ttft_ms": round(t["ttft_ms"]["p50"] - base_ttft_p50, 3) if valid else "",
                "p99_added_ttft_ms": round(t["ttft_ms"]["p99"] - base_ttft_p99, 3) if valid else "",
                "peak_rss_mb": raw[gw]["peak_rss_mb"],
                "errors": len(t["errors"]),
            }
        )
    _write_csv("v1115/streaming_ttft.csv", ttft_rows)
    _write_csv(
        "ttft_overhead.csv",
        [
            {
                "gateway": r["gateway"],
                "available": r["available"],
                "p50_added_ttft_ms": r["p50_added_ttft_ms"],
                "p99_added_ttft_ms": r["p99_added_ttft_ms"],
            }
            for r in ttft_rows
            if r["gateway"] != "gomodel"
        ],
    )

    def _eligible_ceiling_rps(arm: dict[str, Any]) -> float:
        eligible = [
            arm["sweep"][c]["rps"]
            for c in retained_c
            if len(arm["sweep"][c]["errors"]) == 0 and arm["sweep"][c]["latency_p99_ms"] < 1000.0
        ]
        return round(max(eligible), 2) if eligible else 0.0

    r_arm, p_arm = raw["litellm-rust"], raw["litellm-python"]
    d_c16 = direct["sweep"][16]
    _write_csv(
        "v1115/litellm_rust_vs_python.csv",
        [
            {"metric": "p50_added_latency_c16_ms", "litellm_rust": round(r_arm["sweep"][16]["latency_p50_ms"] - d_c16["latency_p50_ms"], 3), "litellm_python": round(p_arm["sweep"][16]["latency_p50_ms"] - d_c16["latency_p50_ms"], 3)},
            {"metric": "p99_added_latency_c16_ms", "litellm_rust": round(r_arm["sweep"][16]["latency_p99_ms"] - d_c16["latency_p99_ms"], 3), "litellm_python": round(p_arm["sweep"][16]["latency_p99_ms"] - d_c16["latency_p99_ms"], 3)},
            {"metric": "streaming_ttft_p50_added_ms", "litellm_rust": round(r_arm["ttft"]["ttft_ms"]["p50"] - base_ttft_p50, 3) if _ttft_valid(r_arm["ttft"]) else "", "litellm_python": round(p_arm["ttft"]["ttft_ms"]["p50"] - base_ttft_p50, 3) if _ttft_valid(p_arm["ttft"]) else ""},
            {"metric": "sustained_rps_ceiling", "litellm_rust": _eligible_ceiling_rps(r_arm), "litellm_python": _eligible_ceiling_rps(p_arm)},
            {"metric": "peak_rss_mb", "litellm_rust": r_arm["peak_rss_mb"], "litellm_python": p_arm["peak_rss_mb"]},
            {"metric": "avg_cpu_percent", "litellm_rust": r_arm["avg_cpu_percent"], "litellm_python": p_arm["avg_cpu_percent"]},
        ],
    )
    print("DONE! All v1.115.1 CSVs written to results/v1115/ and results/ttft_overhead.csv.", flush=True)


if __name__ == "__main__":
    main()
