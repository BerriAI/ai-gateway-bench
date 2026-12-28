# LiteLLM (Python)

Runs the shipped Python proxy from `ghcr.io/berriai/litellm:v1.115.1` (`LITELLM_RUST_FIRST=0`) against the local deterministic mock on port 9000:

```bash
docker run --rm --network host \
  -e LITELLM_RUST_FIRST=0 \
  -e LITELLM_MASTER_KEY=sk-gwbench-0123456789abcdef0123456789abcdef \
  -v "$PWD/gateways/litellm-python/config.yaml:/app/config.yaml:ro" \
  ghcr.io/berriai/litellm:v1.115.1 \
  --config /app/config.yaml --port 8102
```

Using the same image and config as `gateways/litellm-rust` isolates the exact impact of the Rust `/v1/messages` path. When running Locust scenarios, export `GWBENCH_API_KEY=sk-gwbench-0123456789abcdef0123456789abcdef` to match `LITELLM_MASTER_KEY`.
