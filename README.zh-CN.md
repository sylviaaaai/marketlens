# MarketLens MVP

[English](README.md) | **简体中文**

**超越产品本身——基于真实证据的消费者洞察。**

MarketLens 是一款 AI 驱动的消费者洞察平台，通过大语言模型（LLM）结构化提取、产品实体识别与消歧，以及面向品类的评价属性标准化，将非结构化的社交媒体讨论转化为结构化、可溯源的产品洞察。

它面向消费者和产品研究人员，帮助他们了解用户对产品的实际评价、比较反复出现的评价属性，并查看每条观点背后的原始证据。

[体验在线 Foundation Demo](https://marketlens-foundation-demo.onrender.com/) · [中文使用说明](docs/USAGE.zh-CN.md)

![MarketLens 搜索界面](docs/screenshots/search.webp)

## 为什么开发 MarketLens？

小红书等社交媒体平台上积累了丰富的消费者使用经验，但有价值的信息往往分散在帖子、评论和回复中。产品昵称、不同的评价表述以及各异的使用条件，也让系统化比较变得困难。

MarketLens 不直接给出单一推荐，也不生成缺乏证据支撑的总结，而是将独立的用户观点组织为包含品牌、产品、评价属性、情感倾向、使用条件和来源证据的结构化视图。

例如，一条评论 *“我是油皮，这款粉底液用了几个小时之后会变暗。”* 可以被表示为针对特定产品、与氧化暗沉相关的评价属性、负面情感、使用条件及对应原始文本的一条观点记录。这只是示意案例，并非实际研究发现。

## 产品体验

| 步骤 | 用户可以做什么 |
| --- | --- |
| **1. 搜索发现** | 选择产品品类、组合关键词与排序方式，查看预计搜索范围。 |
| **2. 数据采集** | 连接本地小红书 MCP 服务，采集帖子和评论，查看搜索结果及保存的帖子快照。 |
| **3. AI 分析** | 选择相关帖子，核对预计费用，并授权 LLM 执行结构化提取。 |
| **4. 洞察探索** | 浏览聚合后的品牌和产品洞察，查看评价属性与情感倾向，并追溯保存的原文及讨论上下文。 |
| **5. 历史回顾** | 通过历史记录重新查看之前的搜索与分析任务。 |

## 本地应用与公开 Demo

通过本仓库运行本地应用，可以连接自行配置的小红书 MCP 服务采集新数据、授权 Qwen 执行分析，并将数据快照与历史记录保存在自己的设备上。

公开的 Foundation Demo 使用固定的历史搜索结果和预先计算的分析结果进行回放。它用于展示完整工作流程，无需连接自己的 MCP 服务，也不会提交新的 Qwen 分析任务。[打开 Foundation Demo](https://marketlens-foundation-demo.onrender.com/)

下方为本地设置页面示例，API Key 输入框为空，登录状态尚未检查。

![连接与 API 设置](docs/screenshots/settings.webp)

## 技术亮点

| 技术挑战 | 解决方案 |
| --- | --- |
| 产品名称及别名存在歧义 | 产品身份知识库（Identity KB）、限定适用范围的别名规则，以及显式的候选和未归属状态。 |
| 用户评价表述不一致 | 共享评价属性知识库（Aspect KB v0.1.4），并限定各属性的适用品类。 |
| AI 生成的观点难以追溯 | 采用 C2-R1 结构化提取，在结果发布前校验记录及来源证据。 |
| 可复现性与可审计性 | 冻结输入快照、固定提取配置，并保留各次运行的产物。 |
| 采集与模型调用成本 | 可配置的采集上限、范围确认、成本估算及显式授权。 |

## 工作原理

```mermaid
flowchart LR
    A["搜索与采集设置"] --> B["本地小红书 MCP HTTP 服务"]
    B --> C["SQLite 采集数据与来源快照"]
    C --> D["选定的帖子和评论"]
    D --> E["Qwen C2-R1 结构化提取"]
    E --> F["记录与来源证据校验"]
    F --> G["产品身份与 Aspect KB 标准化"]
    G --> H["品牌、产品和评价属性洞察"]
    H --> I["原始证据与讨论上下文"]
```

应用在提取前冻结选定的帖子快照。正式的 C2-R1 配置采用整帖输入，并校验保存的模型响应结构及证据关联。仓库内提供的公开产品身份初始数据用于初始化本地知识库；Aspect KB v0.1.4 对支持的评价属性进行标准化。结果发布层保留候选与未归属身份状态、维护来源关联，并聚合满足当前展示规则的证据。详见 [技术架构](docs/ARCHITECTURE.md)。

## 安装与启动

公开仓库包含应用代码、公开知识库初始数据和合成测试，不包含原始采集数据集或访问凭据。

请使用 Python 3.11。以下命令适用于 Windows PowerShell；在 macOS/Linux 上，请将 `.venv\Scripts\python` 替换为 `.venv/bin/python`。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -c "from marketlens.research.database import initialize; from marketlens.research.mvp_collection import locations; initialize(locations()[1]).close()"
.\.venv\Scripts\python -m streamlit run mvp_app.py --server.address 127.0.0.1 --server.port 8501
```

初始化命令会在配置的位置准备采集数据库。首页可以在初始化之前打开，但首次搜索必须完成数据库初始化。启动本地应用后，请先按照配置指南完成设置，再进行数据采集。[打开本地 MarketLens](http://127.0.0.1:8501/) · [安装与配置](docs/SETUP.md) · [中文使用说明](docs/USAGE.zh-CN.md)

全新安装将分析任务、缓存和发布结果保存在 `local_data/marketlens/analysis/` 下。已有旧版正式分析目录的安装将继续使用原目录。[数据目录与自定义配置](docs/SETUP.md#configuration-boundaries)

## 离线测试

在发行版目录下安装测试依赖并运行：

```powershell
.\.venv\Scripts\python -m pip install -r requirements-test.txt
.\.venv\Scripts\python -m pytest -q
```

测试套件使用合成帖子和模拟模型响应，不需要模型服务凭据，也不依赖历史采集数据集。

## 局限性与未来扩展

搜索覆盖范围与评论采集深度取决于数据来源和配置的采集上限。模型输出可能遗漏证据或错误归属证据；候选和未归属的产品身份需要人工核验。统计结果仅描述选定样本中的已观察证据，不能用于估计消费者总体的观点比例，也不能证明产品身份识别的准确率。模型可用性与使用成本取决于服务提供商及用户账户。

未来可能的扩展方向包括扩大公开产品身份知识库的覆盖范围、增加明确的人工审核流程，以及支持更多数据来源。

## 许可证

版权所有 © 2026 Yijun Liu。目前未授予开源许可证。

独立许可的第三方依赖详见 [第三方声明](docs/THIRD_PARTY.md)。
