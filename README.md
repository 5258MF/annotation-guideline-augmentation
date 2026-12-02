# 自动标注指南驱动的数据扩充实验

研究问题：从少量人工标注归纳指南，用指南标注额外文本后，能否比普通大模型标注扩充训练出更好的小型抽取模型？

ACE 2005 中文实体提及中心词识别是首个试验任务。项目不限定于 ACE，后续可按实验方案纳入其他数据集。

## 项目文档

- [研究目标与实验设计](docs/research-and-experiment.md)：研究问题、三组对照和评价方式。
- [当前进度](docs/current-status.md)：已完成、未开始和待决定的事项；这是当前状态的准确信息入口。
- [接手说明](docs/handoff.md)：关键路径、可以先做的只读工作和开始实验前的约束。
- [ACE 低资源划分与复现](docs/ace-low-resource-split.md)：种子 42、精确抽取规则和复现步骤。
- [相关论文与阅读顺序](papers/README.md)：书目、出处和与本实验的区别。

## 仓库范围

本仓库只放代码、实验文档和复现脚本。以下内容留在本地，不进版本库（见 `.gitignore`）：

- ACE 2005 中文原始归档及其衍生数据、句子划分、抽样清单与评分金标；
- 官方实体指南与论文 PDF，请按原始发行或论文出处自行获取；
- 模型权重、训练检查点、打包产物，以及 `data_process/ace2005/reports/` 下的运行报告。

因此文档里的数据路径说明的是本地布局；按 `data_process/ace2005/scripts/` 下的脚本从自备的原始归档重建，才能得到对应文件。

## 首个试验数据集：ACE 2005 中文

- `source_datasets/ace_2005_Chinese.zip`：ACE 中文原始归档。请遵守原始数据发行许可。
- `datasets/ace2005_chinese_head_entity_mentions/`：已有切句结果、文档划分和标注溯源。包含完整标注，不交给运行标注的模型。
- `trial-data/ace2005-chinese-head-entity-mentions-unified-v1/`：种子 42 的基础划分。训练 4,841 条、验证 1,086 条、测试 1,070 条，分别来自 443、95、95 篇互不重叠的源文档。
- `trial-data/ace2005-chinese-head-entity-mentions-low-resource-v1/`：首轮试验划分，人工种子 500 条、开发 100 条、扩充输入 1,500 条。
- `data_process/ace2005/`：ACE Task Contract、数据转换与验证代码、Validator、Evaluator、测试、验收报告和官方实体指南。官方指南可用于人工参照，不作为自动归纳组的输入。
- `data-annotation-skill-creator/`：现有 Creator 源码快照，用于复用；`releases/data-annotation-skill-creator/release_identity.json` 记录复制时的发布身份，打包出的 zip 不在仓库内。复制发布包不等于启动完整 Creator 流程。

## 实验状态

继续沿用现有任务：识别专名、普通名词及代词提及的 `head`，并预测 `FAC`、`GPE`、`LOC`、`ORG`、`PER`、`VEH`、`WEA` 七类之一。

首轮种子集、开发集和扩充池已按句子固定抽取。模型可见的上下文范围尚未决定；未生成指南、标注扩充语料或训练模型。后续只在本项目内继续实验，不更改来源项目。

两份 `test.jsonl` 是同一原始测试划分的不同表示，仅作为离线评估资料保留。不得交给指南生成器或标注模型。扩充实验须另行导出获准的无标签输入，不要把完整项目目录、原始档案或原始金标交给标注模型。
