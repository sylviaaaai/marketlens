# Setup and configuration

## Local installation

Use Python 3.11 and create a fresh virtual environment as shown in the README. Install `requirements-test.txt` only for the offline suite.

Before the first search, run the following with your virtual environment activated and the same environment variables you will use to run the app.

```sh
python -c "from marketlens.research.database import initialize; from marketlens.research.mvp_collection import locations; initialize(locations()[1]).close()"
```

This selects `research_baseline.db` in the configured collection directory. The default is `local_data/phase1d_v05/`. The initializer creates the schema in a new database or verifies a matching existing schema without resetting it. A search started before initialization reports that the collection database is missing. Launch the app with `python -m streamlit run mvp_app.py --server.address 127.0.0.1 --server.port 8501`. The public identity seed initializes as part of a new analysis.

## XiaoHongShu MCP

1. Install Docker with Compose or install a compatible upstream Xiaohongshu MCP binary. This app uses the HTTP facade on **127.0.0.1:18060**. The included Compose template uses the adapter's target release v2.5.5.
2. Set `XHS_AUTH_TOKEN` in the environment of both the Compose command and the Streamlit process. For a binary installation, set the same value as `AUTH_TOKEN` for the MCP service. The app reads `XHS_AUTH_TOKEN` or `AUTH_TOKEN` from its process environment.
3. Run `docker compose -f compose.mvp.yaml up -d` from this directory, then start MarketLens from the shell that has the token. Open **Settings**, check the connection, and use the login QR code when prompted. The upstream service keeps its login cookies in its own local state or Docker volume. [Upstream Docker and login guide](https://github.com/xpzouying/xiaohongshu-mcp/blob/main/docker/README.md)
4. If connection fails, check service startup, the local port, and whether the configured token matches. The HTTP routes used by the app are `/health`, `/api/v1/login/status`, `/api/v1/login/qrcode`, `/api/v1/feeds/search`, and `/api/v1/feeds/detail`. [Upstream HTTP API](https://github.com/xpzouying/xiaohongshu-mcp/blob/main/docs/API.md)

The Compose interpolation reads shell variables. If you store credentials in a compose-only local env file, export the same variable separately for the app. Keep the loopback binding and protect the local cookie volume.

## Qwen

Create a Model Studio API key with access to `qwen3.8-flash` through the mainland China DashScope compatible endpoint configured by this release. In MarketLens **Settings**, enter the key and save it. **Test key** is an optional live provider check. The running app keeps the saved key in memory. When you select posts and confirm the analysis budget, the provider receives the text for those selected snapshots. [Model Studio compatibility and regional access](https://www.alibabacloud.com/help/en/model-studio/compatibility-of-openai-with-dashscope)

## Configuration boundaries

Keep keys and cookies outside source control. `MARKETLENS_COLLECTION_DATA` selects the collection directory used by both the initializer and the app.

For analysis, a non-empty `MARKETLENS_MVP_BATCH_ROOT` takes precedence. With it unset, an existing `experiments/product_identity_kb/runs/formal_mvp/` in that checkout stays active. New installations use `local_data/marketlens/analysis/`. Selection of a directory performs no data writes or relocation. If you install the candidate in a separate checkout and want to retain an older installation's history, set the analysis and collection overrides to the original absolute paths. Older task artifacts and evidence should remain at their recorded paths. Selecting a different analysis directory intentionally selects a different history.

Completed historical results can be reopened with their original evidence paths intact. Resuming old tasks can require their original code and resources to satisfy version checks. Fresh installs use the shipped public seed. The offline suite supplies simulated collection and Qwen transport.
