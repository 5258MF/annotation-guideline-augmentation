---
name: ace-head-mention-annotate
description: 按本组指南为 ACE 2005 中文文本标注七类头实体提及，生成可校验的 JSONL。适用于扩充批次和标注试跑。
---

# ACE 中文头实体提及标注

给目标 JSONL 中的每条文本标注七类头实体提及，按原顺序提交预测 JSONL。

1. 读[共用标注规范](references/annotation-specification.md)和[本组标注指南](references/annotation-guidelines.md)，按 `sample_id` 对齐目标和相邻片段。标注使用本批目标和配套上下文；金标和测试集留给评估流程。
2. 逐条判断哪些是实体提及、属于哪一类、头部在哪里。需要消歧时看相邻片段，只在目标原文中插入标签。每条写一个 JSON 对象，字段为 `sample_id`、`text`、`annotation`。没有可标提及时，`annotation` 与 `text` 完全相同。
3. 运行 ACE Validator，校验通过后交付。四个路径由操作者提供：

   ```text
   python -B <Skill目录>/scripts/validate_predictions.py --input <目标JSONL> --context <上下文JSONL> --predictions <预测JSONL> --report <本次报告JSON>
   ```

   - 返回 `0` 且报告 `valid=true`：交付。
   - 返回 `1`：按报告修复格式，使用新报告路径复验。未指定预算时，修复一次。
   - 返回 `2` 或修复预算耗尽：报告失败。

资料缺失、目标与上下文对不上，或指南与共用规范冲突时，说明问题并停止。
