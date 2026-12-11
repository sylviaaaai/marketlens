# Runtime architecture

- **Interface**. `mvp_app.py` mounts Streamlit with the local consumer HTML, CSS and JavaScript bundle. The same components render search, settings, collection, history and insights.
- **Collection**. A local worker calls the read-oriented MCP HTTP facade. It records the search plan, attempts, post snapshots and comment hierarchy in SQLite. Media and sanitized artifacts are held in the user runtime directory.
- **Analysis**. The user selects a set of collection snapshots. The formal profile pins the scope, prompt, schema, seed and input digests before C2-R1 extraction. The validator links in-scope evidence with source identifiers. Uncertain or invalid records remain distinguishable.
- **Knowledge and publication**. The public catalog initializes the identity database, and scoped alias rules and append-only identity records support resolution. Aspect KB v0.1.4 normalizes attributes. The aggregation and evidence views read the run's own publication and source snapshots.
- **Runtime data**. The release carries code, static assets, SQL schema, prompts, reviewed public knowledge and synthetic tests. The user's outputs remain in ignored runtime locations.
