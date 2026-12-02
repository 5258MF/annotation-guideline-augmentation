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

## 下次从哪里继续：A 组 BERT 基线

1. 确认中文 BERT-base 权重已完整下载、可本地加载；当前不能假定已缓存完整权重，也没有旧检查点可以接着训练。
2. 只用现有 `seed/training.jsonl` 的 500 条训练、`development/validation.jsonl` 的 100 条做选点与开发评价。建立新的本地训练运行目录。保留字符边界对齐与截断检查，按中心词边界＋实体类别严格匹配评估；不读取 Test、不用扩充池标签做训练。
3. 本机只有 2 GB GPU 显存。此前讨论的初跑候选是冻结 BERT 前 8 层、微调后 4 层和分类头，尚未实测或冻结成论文配置。若采用，必须标注是部分微调，保存模型来源、切分及实际选点规则。后续 B/C 需用相同的下游训练设置才可和 A 比较。

旧的 CEC `tok2vec` 记录来自不同数据和任务，不是本次 BERT 基线；历史设备与 BERT 运行都尚无可核证证据。详见[当前进度](current-status.md#下游训练历史查证与本机状态)。

## 后续执行边界

1. **先使用当前选样，不自动重抽。** 首轮 500／100／1,500 条已经就位。若后续更改扩充池或样本规模，先确认设计并另外留档。若使用相邻上下文，只能来自同一源文档和获准的数据范围，只对目标片段作预测。
2. **模型仅收各自获准的文件。** 指南生成只读任务说明和种子标注；标注模型只读对应的任务说明、目标文本、获准的无标签上下文，以及 C 组专用的指南。扩充池金标单独给固定评估器，原始包、溯源文件和 Test 不交给语义模型。两份 `test.jsonl` 同属一个离线测试划分，不是两个独立测试集。
3. **复用工具，不默认复用全部编排。** 优先复用现有 Task Contract、Validator、Evaluator 和能独立调用的指南组件。若现有生成入口离不开完整验证和修订流程，再另建薄入口。不要直接把之前 Creator Run 或未确认试拆当作正式实验。
4. **有改动或结果时留记录。** 更新[当前进度](current-status.md)，记下数据划分、模型和标注配置、指南版本与失败处理；正式指标出来前不要把 oracle 或工程测试写成论文结果。ACE 数据及其衍生文件仍受原始发行许可约束。
