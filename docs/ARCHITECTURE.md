# Runtime architecture

- **Interface**. `mvp_app.py` mounts Streamlit with the local consumer HTML, CSS and JavaScript bundle. The same components render search, settings, collection, history and insights.
- **Collection**. The `marketlens.research.mvp_collection` worker talks to the MCP HTTP facade through `marketlens/adapters/`. The schema in `marketlens/database/sql/` records the search plan, attempts, snapshots and comment hierarchy. Initialize this collection database before the first search.
- **Analysis**. `marketlens/batch/` freezes the selected snapshots and records the scope, prompt, schema, seed and input digests. `marketlens/extraction/` builds C2-R1 requests and validates records and their source evidence.
- **Knowledge and publication**. `marketlens/knowledge/identity/` uses a public catalog, scoped alias rules and append-only identity records. `marketlens/knowledge/aspects/` loads Aspect KB v0.1.4. Batch evidence projection and cross-post aggregation feed the run's publication and source views.
- **Runtime data**. `marketlens/database/paths.py` resolves the formal analysis root for both the task ledger and its identity stores. A fresh checkout uses `local_data/marketlens/analysis/`. Existing legacy analysis directories continue to serve their original history. [Data locations](SETUP.md#configuration-boundaries)
- **Compatibility and tests**. `experiments/` and `scripts/` contain legacy imports and a synthetic test fixture. The formal app imports its runtime implementation from `marketlens/`. Synthetic regression tests live under `tests/`.
