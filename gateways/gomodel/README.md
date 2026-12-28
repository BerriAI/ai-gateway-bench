# GoModel

Runs the published `enterpilot/gomodel:0.2.15` container image against the local deterministic mock on port 9000:

```bash
docker run --rm --network host \
  -e PORT=8105 \
  -e ANTHROPIC_API_KEY=dummy \
  -e ANTHROPIC_BASE_URL=http://127.0.0.1:9000/v1 \
  -e LOGGING_ENABLED=false \
  -e USAGE_ENABLED=false \
  -e METRICS_ENABLED=false \
  -e RETRY_MAX_RETRIES=0 \
  -e CIRCUIT_BREAKER_ENABLED=false \
  -e MODEL_LIST_URL=off \
  enterpilot/gomodel:0.2.15
```

Requests target `/v1/messages` with model `mock`. The mock upstream exposes `GET /v1/models` so GoModel's startup model registry check succeeds.
