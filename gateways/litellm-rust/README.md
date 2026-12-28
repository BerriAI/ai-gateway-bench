# LiteLLM (Rust)

Runs the shipped Rust gateway binary bundled inside `ghcr.io/berriai/litellm:v1.115.1` against the local deterministic mock on port 9000.

Standalone Rust `/v1/messages` gateway (single binary, apples-to-apples memory comparison with single-runtime gateways):

```bash
docker run --rm --network host \
  --entrypoint /app/.venv/bin/litellm-gateway \
  -e LITELLM_MASTER_KEY=sk-gwbench-0123456789abcdef0123456789abcdef \
  -e LITELLM_CONFIG=/app/config.yaml \
  -e PORT=8101 \
  -v "$PWD/gateways/litellm-rust/config.yaml:/app/config.yaml:ro" \
  ghcr.io/berriai/litellm:v1.115.1
```

Drop-in `LITELLM_RUST_FIRST=1` mode runs the same Rust binary in front of Python for full fallback compatibility on routes not yet admitted in Rust, with identical `/v1/messages` latency and CPU:

```bash
docker run --rm --network host \
  -e LITELLM_RUST_FIRST=1 \
  -e LITELLM_MASTER_KEY=sk-gwbench-0123456789abcdef0123456789abcdef \
  -v "$PWD/gateways/litellm-rust/config.yaml:/app/config.yaml:ro" \
  ghcr.io/berriai/litellm:v1.115.1 \
  --config /app/config.yaml --port 8101
```

`general_settings.master_key: os.environ/LITELLM_MASTER_KEY` is required so the Rust `admit` layer authenticates the master key directly and sets `x-litellm-gateway: rust`. When running Locust scenarios (which default `GWBENCH_API_KEY` to `gwbench`), export `GWBENCH_API_KEY=sk-gwbench-0123456789abcdef0123456789abcdef` so client requests match the `sk-`-prefixed master key required by `v1.115.1`.
