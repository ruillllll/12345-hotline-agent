# 12345 规模评测复现

评测数据位于 `backend/evaluation/gov12345_scale_v1/`。120 份合成制度逐份保存于
`documents/`，包含 2,400 条现行条款，另有 2,400 条已替代的旧版干扰和 120 份合成指南。
1,200 条问题按文档族分为开发和测试各 600 条。测试问题在开发完成后一次性评分。
合成文档使用重复语言模板，不具备真实政策效力，亦不能替代真实坐席金标。

## 命令

在 `backend/` 安装项目及 `scale-eval` 可选依赖。将下列两个路径替换为实际位置。模型目录需包含 `model_manifest.json`、`tokenizer.json` 和 `onnx/model_int8.onnx`，所需模型版本与文件哈希见 `embedding_manifest.json` 的 `model` 字段。芜湖资料目录需包含原始 `frozen_manifest.json` 及其列出的来源、检索段落和样本文件。

```powershell
python -m pip install -e '.[scale-eval]'
$ModelDir = '<BGE 模型目录>'
$WuhuDir = '<芜湖冻结资料目录>'
python -m scripts.evaluate_gov12345_scale prepare --model-dir $ModelDir --wuhu $WuhuDir
python -m scripts.evaluate_gov12345_scale run --model-dir $ModelDir --wuhu $WuhuDir --load-count 24
```

`prepare` 生成本地 `vectors.npz`，`run` 使用该缓存。可为两个命令设置同一个 `--output` 以使用独立目录。脚本拒绝使用与冻结数据、原始芜湖清单或模型哈希不一致的缓存。
每次运行保存在独立的 `runs/` 子目录，`latest.json` 给出最近结果路径。

## 输出与统计

- `dataset.json`、`dev.jsonl`、`test.jsonl` 保存合成文档与评测题。
- `document_manifest.json` 保存 120 份制度文件的 SHA-256。
- `embedding_manifest.json` 保存模型 revision、权重哈希和全部查询缓存键。
- `summary.json`、`report.md` 和各方法 JSONL 保存方法对照、逐题结果及失败分析。
- `gray_rounds.json` 保存真实执行的候选、回放、分组、反馈统计、发布和回滚。
- `wuhu_metrics.json` 与 `wuhu_predictions.jsonl` 单独保存 60 个公开来源的冻结检索结果。
- `latency.jsonl` 保存关闭查询缓存后的实时 BGE CPU 编码及单部门、跨授权部门 API 问答延迟。

纯向量对照和混合方法可访问同一条款、指南及授权范围，生命周期与精确匹配治理作为方法差异。
Recall@5、MRR@5 在有证据问题上计算。引用可核验率和引用金标相关精度分别报告。
综合通过率检查预期动作、目标条款、关键事实及引用合法性，超时和依赖故障不得算安全通过。
该生成器输出原文摘录，因此该分数应表述为事实与安全综合通过率。

两轮实验依次考察查询扩展 Skill 与答复复核 Hook，均只在开发集决定是否发布。
第二轮从基线独立运行，报告各自差值，避免累加为“两轮 Skill 提升”。自动金标评价不等同于真人质检。
部门路由指标以可信属地和事项已知为前提，测试对职责规则和依据的匹配，不涵盖未知属地识别。

NumPy 使用精确余弦召回，模型为真实本地 BGE ONNX。MongoDB、Milvus、Redis 的部署延迟待实测。
延迟测试采用独立存储，排除开发阶段灰度状态，跨部门为两个已授权问答 API 并行后的总耗时。
芜湖指标沿用冻结标签，原始资料的采集完整性和效力风险保存在 `wuhu_audit.json`。
