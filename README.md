# MarketLens — AI-Powered Product Review Analysis from Xiaohongshu

**English** | [简体中文](README.zh-CN.md)

**Beyond the product — evidence-grounded consumer intelligence.**

MarketLens transforms unstructured social media discussions into structured, traceable product insights through LLM-based extraction, product entity resolution, and category-aware aspect normalization.

It is a research workbench for consumers and product researchers who want to understand what people actually say about products, compare recurring evaluation attributes, and inspect the original evidence behind each observation.

![MarketLens search interface](docs/screenshots/search.webp)

## Why MarketLens?

Product discussions on platforms such as Xiaohongshu are rich in consumer experience, but useful feedback is scattered across posts and replies. Product nicknames, inconsistent review language, and different usage conditions make systematic comparison difficult.

Instead of generating a single recommendation or an unsupported summary, MarketLens organizes individual observations into a structured view of brands, products, evaluation attributes, sentiment, usage conditions, and source evidence.

For example, a comment such as *"This foundation darkens after a few hours on my oily skin"* can be represented as an observation about a specific product, an oxidation-related attribute, negative sentiment, a usage condition, and the original supporting text. This is an illustrative example, not a reported finding.

## Product experience

| Step | What the user can do |
| --- | --- |
| **1. Discover** | Choose a product category, combine keyword variants and sort orders, and review the estimated search scope. |
| **2. Collect** | Connect the local Xiaohongshu MCP service, collect posts and comments, and review results and saved post snapshots. |
| **3. Analyze** | Select relevant posts, review the estimated cost, and authorize LLM extraction. |
| **4. Explore** | Browse aggregated brand and product insights, inspect evaluation attributes and sentiment, and trace observations to saved source text and discussion context. |
| **5. Revisit** | Return to previous searches and analysis runs through history views. |

## Local app and public demo

Run the app in this repository to collect fresh data through your local Xiaohongshu MCP service, authorize Qwen analysis, and keep the resulting snapshots and history on your machine.

The public Foundation Demo replays a fixed set of historical searches and previously computed analyses. It illustrates how to browse the workflow without connecting your own MCP service or submitting new Qwen jobs. [Open the Foundation Demo](https://marketlens-foundation-demo.onrender.com/)

The local settings screen below uses an empty API key field and an unchecked login status.

![Connection and API settings](docs/screenshots/settings.webp)

## Technical highlights

| Challenge | Approach |
| --- | --- |
| Ambiguous product names and aliases | Product identity knowledge base, scoped alias rules, and explicit candidate and unresolved states. |
| Inconsistent review language | Shared attribute knowledge base (Aspect KB v0.1.4) with category-specific applicability. |
| Untraceable AI-generated claims | Structured C2-R1 extraction with record and source-evidence validation before publication. |
| Reproducibility and auditability | Frozen input snapshots, pinned extraction configurations, and run-specific artifacts. |
| Collection and model costs | Configurable collection limits, scope review, cost estimation, and explicit authorization. |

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

The public repository includes the application code, public knowledge seeds, and synthetic tests, but not the underlying collected datasets or credentials.

Use Python 3.11. The commands below use Windows PowerShell. On macOS/Linux, replace `.venv\Scripts\python` with `.venv/bin/python`.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -c "from marketlens.research.database import initialize; from marketlens.research.mvp_collection import locations; initialize(locations()[1]).close()"
.\.venv\Scripts\python -m streamlit run mvp_app.py --server.address 127.0.0.1 --server.port 8501
```

The initialization command prepares the collection database at the configured location. The home screen can open before that step, but the first search requires the database. Open the local app and follow the setup guide before collecting data. [MarketLens on localhost](http://127.0.0.1:8501/) · [Setup and configuration](docs/SETUP.md) · [中文使用说明](docs/USAGE.zh-CN.md)

Fresh installations keep analysis tasks, caches, and publications under `local_data/marketlens/analysis/`. Installations with an existing legacy formal analysis directory continue to use it. [Data locations and overrides](docs/SETUP.md#configuration-boundaries)

## Offline tests

Install the test dependencies and run from the release directory:

```powershell
.\.venv\Scripts\python -m pip install -r requirements-test.txt
.\.venv\Scripts\python -m pytest -q
```

The suite uses synthetic posts and simulated model responses and needs no provider credentials or previous datasets.

## Roadmap

- **Develop a dedicated data collection module.** MarketLens currently collects data through the third-party open-source [Xiaohongshu MCP](https://github.com/xpzouying/xiaohongshu-mcp) project. Collecting large batches of posts and comments can take considerable time. I plan to build a dedicated collection module to improve collection efficiency and give MarketLens greater control over its collection workflow.
- **Introduce attribute- and price-based product recommendations.** Early user feedback highlighted the need to find suitable products directly by filtering for desired evaluation attributes and price ranges. I plan to add this functionality, building on MarketLens's existing product-level evidence and incorporating price data, so users can narrow down suitable products according to their preferences and budget while inspecting the supporting consumer feedback.

Both features are planned improvements, not functionality available in the current MVP.

## Usage limitations

Search coverage and comment depth depend on the source and configured collection limits. Model output may omit or misattribute evidence. Candidate and unresolved identities need review. Counts describe observed evidence in the selected sample. They do not estimate consumer prevalence or establish identity recognition accuracy. Model access and costs depend on your provider account.

## Licensing

Copyright © 2026 Yijun Liu. No open-source license is granted at this time.

See [Third-party notices](docs/THIRD_PARTY.md) for separately licensed dependencies.
