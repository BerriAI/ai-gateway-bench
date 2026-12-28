# Bifrost

Runs the published `maximhq/bifrost:v2.9.2` container image against the local deterministic mock on port 9000.

Write `config.json` in an application directory (converted from `config.yaml`) and start Bifrost:

```bash
docker run --rm --network host \
  -e APP_PORT=8103 \
  -v /tmp/gwbench-bifrost:/app/data \
  maximhq/bifrost:v2.9.2
```

Requests target Bifrost's native `/anthropic/v1/messages` route using `anthropic/mock`.
