# 接手说明

先读[当前进度](current-status.md)，再看[研究目标与实验设计](research-and-experiment.md)。这是独立的数据扩充实验项目，后续工作留在本目录。若来源项目的历史文档或 Creator 内部流程与本项目状态不同，不拿它们覆盖本项目当前记录。

## 常用路径

| 需要什么 | 从项目根目录找 |
|---|---|
| 现成训练、验证、测试数据 | [`trial-data/ace2005-chinese-head-entity-mentions-unified-v1/`](../trial-data/ace2005-chinese-head-entity-mentions-unified-v1/README.md) |
| 首轮低资源数据与抽样复现 | [ACE 低资源划分与复现](ace-low-resource-split.md) |
| 文档分组、丰富标注和溯源 | [`datasets/ace2005_chinese_head_entity_mentions/`](../datasets/ace2005_chinese_head_entity_mentions/README.md)；`split_manifest.json` 记录原文档划分 |
| 任务合同及校验、评价 | [`data_process/ace2005/dataset_task_contract.json`](../data_process/ace2005/dataset_task_contract.json)，`data_process/ace2005/scripts/` 下的 `dataset_validator.py`、`dataset_evaluator.py` |
| 官方实体指南 | [`data_process/ace2005/docs/chinese-entities-guidelines-v5.5.pdf`](../data_process/ace2005/docs/chinese-entities-guidelines-v5.5.pdf) |
| 原始压缩包 | `source_datasets/ace_2005_Chinese.zip`；作为溯源保留，不是标注模型的输入 |
| 可复用代码与来源版本 | [`data-annotation-skill-creator/SKILL.md`](../data-annotation-skill-creator/SKILL.md)，[`releases/data-annotation-skill-creator/release_identity.json`](../releases/data-annotation-skill-creator/release_identity.json) |

在项目根目录可以独立复核机械校验与评价工具，不需要打开测试集：

```powershell
python -B -m unittest discover -s data_process/ace2005/tests -p 'test_dataset_*.py'
```

## 下次从哪里继续：第 3 组官方人工指南标注

- 第 1 组 500 条基线和第 2 组 Gold2000 已在 B 电脑完成。训练配置和产物以 B 电脑记录为准，不接续旧 CEC 检查点。
- 第 3 组使用[ACE 标注 Skill](../.agents/skills/ace-head-mention-annotate/SKILL.md)和其[内置标注指南](../.agents/skills/ace-head-mention-annotate/references/annotation-guidelines.md)。操作者在项目根目录运行 `python -B data_process/ace2005/scripts/build_ace_annotation_context.py --input <无标签输入> --output <新上下文 JSONL>`，生成同文档前后各一个非空片段。标注者使用指定目标、配套上下文、共用规范和本组指南；官方 PDF 只供人工复核。第 4 组复用执行入口和规范，使用另行自动归纳的指南。

## 后续执行边界

第 3 组的 500 条种子已分批盲标、校验并做训练侧对照。修订以官方指南为准；不要复用诊断预测或把多版本分数当成正式结果。尚未启动 1,500 条扩充标注。

1. **先使用当前选样，不自动重抽。** 首轮 500／100／1,500 条已经就位。若后续更改扩充池或样本规模，先确认设计并另外留档。若使用相邻上下文，只能来自同一源文档和获准的数据范围，只对目标片段作预测。
2. **模型仅收各自获准的文件。** 第 4 组指南生成只读共用任务说明和 500 条种子标注，不看官方手册或第 3 组指南。第 3、4 组标注只读共用规范、各自指南、目标及无标签上下文。扩充池金标仅供固定评分和单独的 Gold2000 参考组；原始包、溯源文件和 Test 不交给语义模型。
3. **复用工具，不默认复用全部编排。** 优先复用现有 Task Contract、Validator、Evaluator 和能独立调用的指南组件。若现有生成入口离不开完整验证和修订流程，再另建薄入口。不要直接把之前 Creator Run 或未确认试拆当作正式实验。
4. **有改动或结果时留记录。** 更新[当前进度](current-status.md)，记下数据划分、模型和标注配置、指南版本与失败处理；正式指标出来前不要把 oracle 或工程测试写成论文结果。ACE 数据及其衍生文件仍受原始发行许可约束。
