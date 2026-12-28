"""Render the shipped v1.115.1 /v1/messages streaming & memory chart from results/v1115/streaming_ttft.csv."""

from __future__ import annotations

import csv
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parent.parent
CSV_PATH = ROOT / "results" / "v1115" / "streaming_ttft.csv"
OUT = Path(__file__).resolve().parent / "v1115_messages_streaming.png"

LITELLM_COLOR = "#00b34a"
OTHER_COLOR = "#3a3f4b"

LABELS = {
    "litellm-rust": "LiteLLM (Rust v1.115.1)",
    "bifrost": "Bifrost (v2.9.2)",
    "portkey": "Portkey (1.15.2)",
    "litellm-python": "LiteLLM (Python v1.115.1)",
}


def _panel(ax, labels: list[str], vals: list[float], keys: list[str], unit: str, title: str, log: bool = False) -> None:
    if not vals:
        ax.set_title(title, fontsize=11, fontweight="bold", loc="left", pad=10)
        ax.text(0.5, 0.5, "No valid samples", ha="center", va="center", transform=ax.transAxes, color="#666")
        ax.axis("off")
        return
    order = sorted(range(len(vals)), key=lambda i: vals[i], reverse=True)
    o_labels = [labels[i] for i in order]
    o_vals = [vals[i] for i in order]
    o_colors = [LITELLM_COLOR if keys[i] == "litellm-rust" else OTHER_COLOR for i in order]
    floor = min(o_vals) / 3.0 if log else 0.0
    bars = ax.barh(range(len(o_vals)), o_vals, left=floor if log else 0, color=o_colors, height=0.6)
    ax.set_yticks(range(len(o_vals)))
    ax.set_yticklabels(o_labels, fontsize=10)
    ax.set_title(title, fontsize=11, fontweight="bold", loc="left", pad=10)
    ax.set_xlabel(f"{unit} (lower is better)", fontsize=9, color="#666")
    for spine in ("top", "right", "left"):
        ax.spines[spine].set_visible(False)
    ax.tick_params(left=False)
    if log:
        ax.set_xscale("log")
        ax.set_xlim(floor, max(o_vals) * 2.5)
    else:
        ax.set_xlim(0, max(o_vals) * 1.2)
    for bar, value in zip(bars, o_vals):
        x = bar.get_width() + floor if log else bar.get_width()
        offset = x * 0.12 if log else max(o_vals) * 0.02
        ax.text(x + offset, bar.get_y() + bar.get_height() / 2, f"{value:.2f}" if log else f"{value:.1f}", va="center", fontsize=9, fontweight="bold", color="#222")


def main() -> None:
    with CSV_PATH.open(newline="") as f:
        rows = [r for r in csv.DictReader(f) if r["gateway"] in LABELS]
    ttft_rows = [
        r for r in rows
        if r.get("available", "True") == "True" and r.get("p50_added_ttft_ms", "") != ""
    ]
    rss_rows = [r for r in rows if r.get("peak_rss_mb", "") != ""]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.5, 3.8))
    _panel(
        ax1,
        [LABELS[r["gateway"]] for r in ttft_rows],
        [float(r["p50_added_ttft_ms"]) for r in ttft_rows],
        [r["gateway"] for r in ttft_rows],
        "p50 added streaming TTFT (ms, log scale)",
        "Streaming /v1/messages TTFT overhead",
        log=True,
    )
    _panel(
        ax2,
        [LABELS[r["gateway"]] for r in rss_rows],
        [float(r["peak_rss_mb"]) for r in rss_rows],
        [r["gateway"] for r in rss_rows],
        "Peak container RSS (MiB)",
        "Deploy footprint: peak memory",
    )
    fig.suptitle("Shipped v1.115.1 /v1/messages streaming benchmark (published container images)", fontsize=13, fontweight="bold", x=0.02, ha="left")
    fig.text(
        0.02,
        -0.02,
        "Measured on one 4-vCPU / 15 GiB host (--network host) against the deterministic Rust mock. Streaming TTFT measured at first content_block_delta (n=60, c=16, 0 errors).",
        fontsize=7,
        color="#777",
        ha="left",
    )
    fig.tight_layout(rect=(0, 0.04, 1, 0.92))
    fig.savefig(OUT, dpi=150, bbox_inches="tight", facecolor="white")
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
