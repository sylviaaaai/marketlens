# Setup and configuration

## Local installation

Use Python 3.11 and create a fresh virtual environment as shown in the README. Install `requirements-test.txt` only for the offline suite. The app writes collection records and source snapshots under `local_data/phase1d_v05` and formal analysis artifacts under `experiments/product_identity_kb/runs/formal_mvp` on first use. The public identity seed is checked in as JSON. No manual database or seed import is required.

## XiaoHongShu MCP

1. Install Docker with Compose or install a compatible upstream Xiaohongshu MCP binary. This app uses the HTTP facade on **127.0.0.1:18060**. The included Compose template uses the adapter's target release v2.5.5.
2. Set `XHS_AUTH_TOKEN` in the environment of both the Compose command and the Streamlit process. For a binary installation, set the same value as `AUTH_TOKEN` for the MCP service. The app reads `XHS_AUTH_TOKEN` or `AUTH_TOKEN` from its process environment.
3. Run `docker compose -f compose.mvp.yaml up -d` from this directory, then start MarketLens from the shell that has the token. Open **Settings**, check the connection, and use the login QR code when prompted. The upstream service keeps its login cookies in its own local state or Docker volume. [Upstream Docker and login guide](https://github.com/xpzouying/xiaohongshu-mcp/blob/main/docker/README.md)
4. If connection fails, check service startup, the local port, and whether the configured token matches. The HTTP routes used by the app are `/health`, `/api/v1/login/status`, `/api/v1/login/qrcode`, `/api/v1/feeds/search`, and `/api/v1/feeds/detail`. [Upstream HTTP API](https://github.com/xpzouying/xiaohongshu-mcp/blob/main/docs/API.md)

The Compose interpolation reads shell variables. If you store credentials in a compose-only local env file, export the same variable separately for the app. Keep the loopback binding and protect the local cookie volume.

## Qwen

Create a Model Studio API key with access to `qwen3.8-flash` through the mainland China DashScope compatible endpoint configured by this release. In MarketLens **Settings**, enter the key and save it. **Test key** is an optional live provider check. The running app keeps the saved key in memory. When you select posts and confirm the analysis budget, the provider receives the text for those selected snapshots. [Model Studio compatibility and regional access](https://www.alibabacloud.com/help/en/model-studio/compatibility-of-openai-with-dashscope)

## Configuration boundaries

Keep keys and cookies outside source control. `MARKETLENS_COLLECTION_DATA` and `MARKETLENS_MVP_BATCH_ROOT` can select separate local runtime directories subject to the application isolation rules. For normal public use, leave both unset. Fresh installs need no research workspace or external seed. The bundled tests supply their own simulated collection and Qwen transport.
