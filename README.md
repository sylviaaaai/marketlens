# MarketLens MVP v0.5.0

**Evidence-grounded consumer intelligence from social media discussions.**

MarketLens transforms unstructured social media discussions into structured, evidence-linked product insights through LLM-based extraction, product entity resolution, and category-aware aspect normalization.

Product reviews and comment threads contain valuable first-hand consumer feedback, but product aliases, fragmented discussions, and inconsistent evaluation language make it difficult to compare products systematically. MarketLens addresses this problem by turning selected posts and comments into standardized, traceable product observations while retaining their original evidence and context.

## What MarketLens does

- **Discover:** Search Xiaohongshu using configurable product categories, keyword variants, and sort orders.
- **Extract:** Identify product mentions, evaluation attributes, sentiment, usage conditions, and supporting evidence from selected discussions.
- **Normalize:** Resolve product identities and map evaluation attributes to a shared knowledge base with category-specific applicability.
- **Explore:** Browse aggregated brand, product, and attribute insights and trace individual observations back to their source snapshots and surrounding replies.

## Technical highlights

| Challenge | Approach |
| --- | --- |
| Ambiguous product names and aliases | A product identity knowledge base, scoped alias rules, and explicit candidate and unresolved identity states help avoid forced attribution. |
| Inconsistent review language | Aspect KB v0.1.4 standardizes evaluation attributes while accounting for category applicability. |
| Untraceable AI-generated claims | Structured C2-R1 extraction validates response records, source identifiers, and evidence links before publication. |
| Reproducibility and auditability | Frozen input snapshots, pinned extraction configurations, and run-specific artifacts preserve the context of each analysis. |
| Collection and model costs | Configurable collection limits, analysis scope review, cost estimation, and explicit authorization before live extraction. |

## Screenshots

The search page and product insights were captured in Chrome from this release. The insights use synthetic posts.

![MarketLens search setup](docs/screenshots/search.png)

![MarketLens product insights with synthetic posts](docs/screenshots/products.png)

## Workflow

1. In **Search**, choose a category, keyword variants and sort orders.
2. In **Settings**, connect to your local Xiaohongshu service and complete login. Run collection and review any partial results.
3. Select posts, review the analysis scope and estimated cost, and explicitly authorize extraction.
4. Browse brand and product insights. Use source snapshots, replies and search or analysis history to trace the results.

## How it works

```mermaid
flowchart LR
    A["Search and collection settings"] --> B["Local XiaoHongShu MCP HTTP service"]
    B --> C["SQLite collection and source snapshots"]
    C --> D["Selected posts and comments"]
    D --> E["Qwen C2-R1 structured extraction"]
    E --> F["Record and source validation"]
    F --> G["Product identity and Aspect KB normalization"]
    G --> H["Brand, product and attribute insights"]
    H --> I["Original evidence and discussion context"]
```

The app freezes the selected post snapshots before extraction. The formal C2-R1 profile uses whole-post input and validates the saved response shape and evidence links. A checked-in public identity seed initializes the local knowledge base. Aspect KB v0.1.4 standardizes supported attributes. The publication layer tracks candidate and unresolved identities, keeps source links, and aggregates the evidence that meets the current display rules. See [Architecture](docs/ARCHITECTURE.md).

## Install and launch

The public repository includes the application code, public knowledge seeds, and synthetic tests, but not collected user data or credentials.

Use Python 3.11. The commands below use Windows PowerShell. On macOS/Linux, replace `.venv\Scripts\python` with `.venv/bin/python`.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m streamlit run mvp_app.py --server.address 127.0.0.1 --server.port 8501
```

Open [MarketLens on localhost](http://127.0.0.1:8501/). The home screen starts without a provider key, cookies, a database or an earlier MarketLens installation. See [setup and configuration](docs/SETUP.md) before live use and [中文使用说明](docs/USAGE.zh-CN.md) for a Chinese walkthrough.

## Offline tests

Install the test dependencies and run from the release directory:

```powershell
.\.venv\Scripts\python -m pip install -r requirements-test.txt
.\.venv\Scripts\python -m pytest -q
```

The suite uses synthetic posts and simulated model responses. It blocks real network connections and needs no provider credentials or previous datasets.

## Limitations and possible extensions

Search coverage and comment depth depend on the source and configured collection limits. Model output may omit or misattribute evidence. Candidate and unresolved identities need review. Counts describe observed evidence in the selected sample. They do not estimate consumer prevalence or establish identity recognition accuracy. Model access and costs depend on your provider account.

Possible future work includes broader public identity coverage, explicit review workflows and support for additional sources.

## Licensing

Copyright © 2026 Yijun Liu. No open-source license is granted at this time.

See [Third-party notices](docs/THIRD_PARTY.md) for separately licensed dependencies.
