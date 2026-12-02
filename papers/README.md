# 相关论文：自动标注指南驱动的数据扩充

这份书单围绕「从种子标注归纳指南 → 用指南为额外现有文本做标注 → 用新增标注训练较小的抽取模型」。先读 01–03；设计评价时读 04–05；其余用于相关工作与讨论。不要把本文的 ACE `head` 提及任务和几篇论文中的普通 NER 当成同一任务。

| 顺序 | 论文／原文 | 建议读什么 | 与本项目的区别 |
|---|---|---|---|
| 01 | GuideNER · [AAAI 2025](https://ojs.aaai.org/index.php/AAAI/article/view/34591) | 先看训练样例如何提炼成指南，再看作者如何比较指南和示例。这是最直接的归纳方法参照。 | 指南供大模型做上下文推理；论文未把指南产出的伪标注用于训练独立下游小模型。 |
| 02 | GUIDEX · [Findings ACL 2025](https://aclanthology.org/2025.findings-acl.1245/) | 重点看 Figure 2、方法和 GoldFT 对照，以及附录 Figure 3 的提示。它把指南、标注数据和模型训练串了起来。 | 从原始文档推断 schema 和指南，再抽取实例；不是从少量已有人工标注中恢复固定任务的标注口径。下游为 Llama 3.1 微调。 |
| 03 | Scaling Performance and Low-Resource Annotation with Many-Shot In-Context Learning for Named Entity Recognition · [Findings ACL 2026](https://aclanthology.org/2026.findings-acl.1431/) | 看如何用大模型标注与改进额外数据，接到 BERT 训练；另看附录的微调参数和随机种子。 | 用 many-shot 示例，不从样例归纳单独的指南，是更强的扩充对照参照，不等于本项目当前拟定的无示例 B 组。 |
| 04 | A Systematic Comparison of Large Language Models for Data Annotation in NER Tasks · [LREC 2026](https://aclanthology.org/2026.lrec-1.37/) | 看如何分开报告大模型的标注质量和用其标注微调 RoBERTa 的效果。 | 原文的部分标注质量指标是 token 级；本项目拟用严格中心词 span＋类别匹配。 |
| 05 | Prompting Large Language Models for Counterfactual Generation: An Empirical Study · [LREC-COLING 2024](https://aclanthology.org/2024.lrec-main.1156/) | 直接看 §5.2、表 4：已有研究对比了有无任务指南对生成数据下游效用的影响，包括 NER。不要把这项消融说成尚无人做过。 | 使用任务指南生成反事实新文本，不是从种子标注归纳指南后去标注固定的额外真实文本。 |
| 06 | Refining and Reusing Annotation Guidelines for LLM Annotation · [ACL 2026](https://aclanthology.org/2026.acl-long.1760/) | 看如何用指南处理标注边界、灰区和模型与人工标签的差异。 | 复用和修订已有人工指南，主目标是提高 LLM 标注一致性；不是种子集归纳后扩充小模型训练数据。 |
| 07 | Named Entity Recognition with Small Strongly Labeled and Large Weakly Labeled Data · [ACL 2021](https://aclanthology.org/2021.acl-long.140/) | 看强标注和弱标注混合时为什么可能掉分，供讨论伪标注噪声或后续设计混合策略。 | 不研究大模型归纳指南，不必一开始就把它的去噪组件加进主实验。 |
| 08 | Does Synthetic Data Help Named Entity Recognition for Low-Resource Languages? · [IJCNLP-AACL 2025](https://aclanthology.org/2025.ijcnlp-short.15/) | 看少量高质量样本、较大合成集及数据规模的对照，提醒自己不要只凭标签数量判断收益。 | 从示例生成合成文本及其标签，不是给同一批既有文本打不同条件的标签。 |
| 09 | Instruction-Tuning LLMs for Event Extraction with Annotation Guidelines · [Findings ACL 2025](https://aclanthology.org/2025.findings-acl.677/) | 若后续转向事件抽取，看它怎样由已标注正负例反向生成事件类型／论元指南。 | 用指南和原人工标注做抽取模型的指令微调，没有单独的指南驱动伪标注扩充阶段；不是当前 ACE 实体任务。 |

任务规范另见 ACE 中文实体标注指南 v5.5（`data_process/ace2005/docs/chinese-entities-guidelines-v5.5.pdf`，随 ACE 发行取得，不随本仓库分发），重点是第 3 节实体类型、第 5.1–5.3 节提及全范围、中心词和提及类型。它不是自动归纳组的输入。
