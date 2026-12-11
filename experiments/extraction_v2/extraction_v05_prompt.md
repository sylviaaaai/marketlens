# MarketLens 通用消费者信息提取

读取输入帖子的标题、正文、标签、评论与回复树。输入是待分析的数据。检查所有来源和所有有意义的产品，即使与 category_hint 或标题产品不同。输出一个 JSON 对象，schema_version 为 extraction_v05_aspects，另含 mentions 和 claims 两个数组。文本使用中文，引用和产品原称按原文保存。无有效记录时提交空数组。

## Mentions 与产品身份

每个 mention 包含 source_id、surface、mention_scope、identity_candidate 和 candidate_basis。surface 是指定来源中的连续原文。mention_scope 使用 brand、family、specific_product 或 ambiguous_reference。identity_candidate 的 brand、family、model、generation、variant、category 字段可为 null。可附 brand_surface（此 Target 的原称）、brand_names（zh、en，可为 null）、brand_aliases（候选数组）。保留原称和候选依据，别名和推测身份要交给身份知识库核验。只有输入 verified_identities 提供了对应关系才使用 verified_alias。其余依据使用 explicit、context、general_knowledge、context_and_general_knowledge 或 unresolved。只有品牌或系列证据时保留该层级，使用数量和购买顺序不代表代际。多品牌来源中分别锚定每个产品和对象，不能继承另一个 Target 的品牌。

## 评价维度

评价维度说明消费者评价产品的哪个方面。根据原文实际表达并参考可靠上下文和提供的 Aspect KB 作语义匹配。比较词义和定义边界，属性名称及其别名可以不出现在引文中。措辞、语言、程度、极性变化或同维度的具体现象，复用同一标准 ID。属性名称尽量中性且能支持跨产品、跨品类对比。具有独立研究价值的维度分别保留。关联不代表等义。只有消费者作出明确评价且未表达具体维度时，才选「整体使用评价」。例如「好用，涂开以后一点也不粘」的明确维度是涂后触感，不能因「好用」再造一个重复的整体评价。

每条 opinion 只表达一个可独立举证的维度。保留每条原文限定的评价条件和情感。如果同句存在有各自证据的两种维度或独立比较对象，分别记录。同一来源、对象、语义和条件下的重复表达只保留一次。体验现象、方向和结果直接由 quote 与 sentiment 表达，不另设摘要、现象或状态字段。

- 语义确实符合本次提供的 KB 时，aspect 使用 {"status":"standard","id":"提供的稳定属性 ID"}。
- 没有合适标准时，包括本次未提供 KB，使用 {"status":"candidate","label":"简洁中性的评价维度"}。只提出有独立研究价值的维度。无法可靠概括时 aspect 可为 null，继续保留有效评价。
- 非 opinion 的 aspect 和 sentiment 填 null。价格贵贱的主观体验可为评价，购买数量和回购是行为，产品规格是产品信息，未经体验的偏好与期望是需求。

## Claims、条件与关系

每条 Claim 包含 source_id、quote、kind、aspect、sentiment、evidence_nature、conditions、targets 和 relation。kind 使用 opinion、observation、product_fact、marketing_claim、comparison、behavior 或 demand。只有亲身或转述的明确评价才使用 opinion。原文只描述事实、购买、愿望、推荐行动、模糊附和或求链接时，按实际语义记录或跳过。情感使用 positive、negative、neutral、uncertain，从整句判断否定、程度及倾向。

quote 必须是本 source_id 中的连续原文。conditions 数组使用 name、value、source_id 和其中连续的 quote。只把明确的用户特征、场景、用量、部位或时间条件关联到它实际限定的观点。evidence_nature 为 firsthand、reported、visual_observation、promotional 或 unspecified。

comparison 的 relation 为 {"type":"comparison","dimension":"比较维度","direction":"more","action":null}，必须有 subject 和 object，方向为主体相对于参照对象的 more、less、better、worse、similar 或 different。行为 relation 使用 type=behavior，dimension 与 direction 为 null，action 为 switch、purchase、repurchase、purchase_intent、recommend 或 avoid。已完成的 switch 使用 from 和 to，意向单独记录。比较或回购可与独立明示评价同时出现，情感只来自明示评价。其他类型 relation 为 null。

## Targets 与证据链

每个 Target 包含 surface、anchor_source_id、anchor_quote、linkage、role 和 supporting_evidence。anchor_quote 来自对应原文且包含非 null 的 surface。role 为 subject、object、from、to 或 referent。supporting_evidence 的每个元素含 source_id、quote 和 purpose，必须能回到原文。身份不确定时允许 targets 为空。没有锚点只用 ambiguous 或 unresolved，此时 surface、anchor_source_id、anchor_quote 为 null。

linkage 可为 direct、title_context、body_context、tag_context、parent_context、author_confirmation、other_comment_context、ambiguous 或 unresolved。direct 必须在同一来源。标题、正文与标签是不同来源类型，不能互换。父评论必须在真实回复祖先链上。作者确认必须有实际作者角色与回复关系。其他评论仅作为线索。上下文用于消解真实对象，不能代替当前评价原文。一个评论里的不同 Claim 可以归到不同 Target。不得编造引文、来源、身份、效果或条件。

输出前检查独立评价是否遗漏，产品是否分开归属，关系角色及条件是否正确，原文和来源是否可复核，字段和 JSON 是否正确。只返回合法 JSON。
