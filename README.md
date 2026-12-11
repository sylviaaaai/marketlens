# MarketLens MVP v0.5.0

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

### 1. Collect and select relevant posts

Track search and collection progress, inspect engagement metrics, and choose which posts enter the AI analysis.

![Collection progress and post selection](docs/screenshots/collection.webp)

### 2. Explore brand-level consumer insights

An example foundation research run displays **182 brands, 2,028 valid evaluation records, and 458 research posts**. Brand cards highlight sentiment distributions and frequently discussed attributes, allowing users to explore the sample rather than rely on a single recommendation.

![Foundation brand insights overview](docs/screenshots/brand-insights.webp)

### 3. Drill down into product-level evidence

Filter by product or series, evaluation attribute, and sentiment. Individual observations retain supporting text and usage conditions, and can be expanded to inspect the source discussion.

![Product attributes, sentiment, and supporting evidence](docs/screenshots/product-detail.webp)

These screenshots come from actual MVP research sessions. The foundation run was partially completed; AI-extracted observations have not been independently verified by a human. Counts describe the selected sample and are not representative market estimates.

<details>
<summary><strong>Additional screenshots — full workflow, history, and settings</strong></summary>

#### Search history

Resume earlier collection tasks and review their status.

![Search history](docs/screenshots/search-history.webp)

#### Post selection

Control the analysis scope before proceeding to extraction.

![Selected posts and extraction entry](docs/screenshots/post-selection.webp)

#### Saved post snapshot

Inspect a collected discussion before including it in the analysis. Source media is omitted from the public screenshot.

![Saved post snapshot](docs/screenshots/source-snapshot.webp)

#### Analysis history

Review separate extraction runs, the selected post count, completion status, and resulting brand counts.

![Analysis run history](docs/screenshots/analysis-history.webp)

#### Connection settings

Manage the local Xiaohongshu connection and the Qwen API configuration. The screenshot shows an unconfigured API key field.

![Connection and API settings](docs/screenshots/settings.webp)

</details>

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
