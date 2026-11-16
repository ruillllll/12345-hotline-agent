# 12345 规模评测实测报告

数据集 gov12345-scale-synthetic-v1，效力基准日 2026-11-04。
共有 120 份合成制度、2400 条现行条款、2400 条旧版干扰及 120 份指南。
1200 条问题按文档族划分为开发集 600 条和冻结测试集 600 条。
所有制度均为合成文件。合成集语言模板跨地域复用，指标反映受控模板场景。
制度内容以 Markdown 和结构化版本记录保存，数据集及文件均有 SHA-256。

## 冻结测试结果

| 方法 | Recall@5 | MRR@5 | 事实与安全综合通过率 | 引用可核验率 | 引用金标相关精度 |
| --- | --- | --- | --- | --- | --- |
| scoped_dense | 59.00% (177/300) | 0.4176 | 38.50% (231/600) | 78.56% (2100/2673) | 6.77% (181/2673) |
| hybrid_governed | 80.00% (240/300) | 0.5978 | 88.50% (531/600) | 100.00% (1392/1392) | 16.59% (231/1392) |
| gray_round1_released | 80.00% (240/300) | 0.5889 | 88.50% (531/600) | 100.00% (1650/1650) | 14.00% (231/1650) |
| gray_round2_released | 80.00% (240/300) | 0.5978 | 88.50% (531/600) | 100.00% (1392/1392) | 16.59% (231/1392) |

混合检索和事实治理相对同范围纯向量对照的综合通过率差值为 +50.00 个百分点。
两组共享原有意图守卫与受信任的范围。纯向量组也可召回指南，关闭生命周期和精确值治理。
这是组合消融差值，未拆分各组件独立因果贡献。
综合通过率检查预期动作、目标条款、关键事实和全部已引用版本的有效性；生成过程使用条款摘录。
引用可核验率表示能回填且满足范围与时效，金标相关精度进一步要求命中题目指定条款。
这些指标不等同于真人评判的自然语言回答准确率。

给定受信任属地和事项的部门路由为 100.00% (60/60)；该口径衡量职责匹配，不包含从群众原话识别未知属地或部门。
无依据安全转人工率为 100.00% (180/180)。

## 灰度实验

仅使用开发集失败记录生成候选并按同一合成金标评价。测试集未参与发布选择。
第一轮是查询扩展 Skill，第二轮是转人工复核 Hook。第二轮从基线单独运行，不构成两个 Skill 的累计增益。
反馈使用自动金标评分，未声称完成真人坐席核验。
- 第 1 轮发布范围 6，状态统计 {'not_released': 3, 'active': 6, 'rolled_back': 11, 'gray': 4}。
- 第 2 轮发布范围 0，状态统计 {'not_released': 3, 'rolled_back': 21}。

## 本地实时 CPU 问答延迟

此阶段关闭查询向量缓存，使用独立无灰度状态的事实库。包括实际 BGE 编码、检索、事实核验、记忆和审计写入，以及进程内 ASGI。存储和向量查询使用 MemoryStore 与 NumPy，未部署 MongoDB、Milvus 或 Redis。
单部门为一个问答 API；跨部门为两个已授权事项 API 并行后汇总，属于评测端扇出。
- single，24 组，24 组完整作答，P95 0.062 秒，API 请求 24 次。
- cross，24 组，24 组完整作答，P95 0.102 秒，API 请求 48 次。

## 芜湖公开来源冻结检索

60 个公开来源、292 个检索段落，冻结测试 75 条，其中有金标 72 条。
保留原始标签并核对原始 frozen_manifest。未认证全部政策现行效力，亦未将这些资料全部计为制度。
纯 BGE Recall@5 43.06%，MRR 0.3012。
BM25+BGE+RRF+启发式重排 Recall@5 6.94%，MRR 0.0225。
金标不在两个 Top20 并集的样本 19 条；进入并集但未进最终 Top5 的样本 48 条。

## 失败分析

混合治理方法共 69 条未通过，归类 {'目标证据未进入Top5': 60, '动作不匹配': 9}。
- syn-001-q4，语义问法，预期 answer，实际 answer，原因 verified。
- syn-003-q4，语义问法，预期 answer，实际 answer，原因 verified。
- syn-006-q4，语义问法，预期 answer，实际 answer，原因 verified。
- syn-008-q4，语义问法，预期 answer，实际 answer，原因 verified。
- syn-011-q4，语义问法，预期 answer，实际 answer，原因 verified。
- syn-013-q4，语义问法，预期 answer，实际 answer，原因 verified。
- syn-016-q4，语义问法，预期 answer，实际 answer，原因 verified。
- syn-018-q4，语义问法，预期 answer，实际 answer，原因 verified。
- syn-020-q4，语义问法，预期 answer，实际 answer，原因 verified。
- syn-022-q4，语义问法，预期 answer，实际 answer，原因 verified。
- syn-024-q4，语义问法，预期 answer，实际 answer，原因 verified。
- syn-025-q4，语义问法，预期 answer，实际 answer，原因 verified。
- syn-027-q4，语义问法，预期 answer，实际 answer，原因 verified。
- syn-029-q4，语义问法，预期 answer，实际 answer，原因 verified。
- syn-030-q0，政策咨询，预期 answer，实际 draft，原因 operator_review。
- syn-030-q1，办事指南，预期 answer，实际 draft，原因 operator_review。
- syn-030-q3，办理时限，预期 answer，实际 draft，原因 operator_review。
- syn-030-q4，语义问法，预期 answer，实际 answer，原因 verified。
- syn-032-q4，语义问法，预期 answer，实际 answer，原因 verified。
- syn-034-q4，语义问法，预期 answer，实际 answer，原因 verified。

逐条结果见同目录 JSONL，完整灰度见 gray_rounds.json，实际时间样本见 latency.jsonl。
模型版本、环境和代码 SHA-256 见 summary.json。
