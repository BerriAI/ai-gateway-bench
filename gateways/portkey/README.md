# Portkey

Runs the published `portkeyai/gateway:1.15.2` container image against the local deterministic mock on port 9000:

```bash
docker run --rm --network host portkeyai/gateway:1.15.2
```

Portkey listens on port 8787 by default. Send `x-portkey-provider: anthropic`, `x-portkey-custom-host: http://127.0.0.1:9000/v1`, and `x-api-key: dummy` on `/v1/messages` requests with model `mock`.
