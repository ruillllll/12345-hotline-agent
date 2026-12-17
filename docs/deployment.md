# 12345 热线政策助手部署与高并发方案

## 1. 本地演示与政策管理

按照[服务联调说明](gov12345-live.md)配置上传、审核及坐席权限。已有 `.env.local` 的环境请使用[本地组合配置](gov12345-live.md#已有本地环境)。从标准配置新建环境时，在项目根目录执行以下命令。

```bash
test -f .env || cp .env.example .env
# 按联调说明填写密钥、存储和政策索引配置后启动
docker compose up --build
```

登录后进入[政策管理](http://localhost:8080/hotline/policies)，完成文件上传、独立审核和发布。用同一授权事项进入[政策问答](http://localhost:8080/hotline/qa)，核对引用版本、条款原文和官方来源。

## 12345 政务坐席

pi、政策审核发布和 Milvus 写入的配置与步骤见[服务联调](gov12345-live.md)。

1. `.env.example` 已设置 `GOV12345_MODE=true` 和 `SEED_DEMO_USERS=false`。已有部署应核对实际配置。
   未显式设置政务开关时，后端代码默认关闭。更改后重启后端，前端工作台位于 `/hotline`。
   `GOV12345_MILVUS_URI`、`GOV12345_MILVUS_COLLECTION`、`GOV12345_MILVUS_TOKEN` 和
   `GOV12345_EMBEDDING_MODEL` 仅配置给后端。无 Milvus 配置时使用 BM25。
2. 坐席先使用现有登录取得会话，再由可信身份管理员在 `gov12345_principals` 按用户 ID 配置
   `assignments`。每项包含 `scope`、`matter_code`、`allowed_levels`、`grants`。
   授权明确到地域、条线、部门和数据标签。通用管理员角色不会自动得到政务授权。
   普通坐席操作需同一授权覆盖公开政策及工单。灰度管理员需配置权限，回放还需独立的同范围政策读取授权。
3. 政务 Mongo 模式要求 `SEED_DEMO_USERS=false` 和至少 32 字符的独立随机 `AUTH_SECRET`。
   上线前应撤销已存在的演示账号及会话。确认 MongoDB、Redis、Milvus、策略和审计权限。审计应用路径仅追加，
   生产应为审计集合配置只插入的写入角色和独立的归档保留策略，并验证备份恢复。
   对 `gov12345_cases`、Trace、反馈和身份授权配置合适的访问、留存和清理规则。
4. 关注超时转人工、未核验引用、职责交叉、灰度两组评价和回滚日志。
   试运行灰度固定 50%，至少各组 2 条坐席或质检评价；候选落后超过 10 个百分点可自动回滚。
   这些是本地演示门槛，实际部署应由业务方制定样本量和发布规则。
5. 故障时可回滚策略，或关闭 `GOV12345_MODE` 后重启停用政务服务。通用问答仍保留。已生成工单和审计数据
   仍需按内部保留规则处理。接口的 `submit` 只写本系统内部待分办状态。

### 本地验收命令

在 `backend/` 安装项目测试依赖后执行以下命令。测试可显式使用可写的 `--basetemp`。

```powershell
python -m pytest -q
python -m scripts.evaluate_gov12345 --load-count 24 --parallel 4 --output evaluation/gov12345_stage8_result.json
```

Windows 本地构建如果遇到 standalone 链接权限问题，可在 `web/` 设置
`$env:NEXT_STANDALONE='0'` 后运行 `npm run build`。容器默认仍使用 standalone。

## 2. 部门 Agent 部署样例（K8s）

`deploy/` 目录提供：

- `deploy/k8s/` —— 原生 YAML 清单（namespace / mongodb / redis / orchestrator / loop-engine / dept-agent / gateway / monitoring）
- `deploy/helm/wenshu/` —— Helm Chart，模板化部署新部门 Agent

```bash
helm install wenshu deploy/helm/wenshu -n wenshu --create-namespace \
  --set secrets.deepseekApiKey=... --set secrets.relayApiKey=...
```

### 部门 Agent 弹性伸缩

每个部门 Agent 是独立 Deployment + HPA，按 `wenshu_dept_agent_inflight` 自定义 Pods 指标伸缩：

- 城市管理示例使用 `minReplicas=1`、`maxReplicas=5`。
- 政务服务和民政服务示例使用 `minReplicas=2`、`maxReplicas=20`。

新增部署项时在 `departments` 列表中保留现有部门并追加配置。详见[部署清单与镜像构建](../deploy/README.md)。

## 3. 高并发关键设计

| 设计点 | 实现 |
|---|---|
| 部门级隔离 | 独立 Deployment + HPA，Pod 反亲和 |
| 共享检索 | Mongo 共享向量 + 基于 active chunks 的无状态 BM25，避免 Pod 索引漂移 |
| 异步处理 | 入库/反馈唤醒/Loop 走 Redis Stream；上传文件由 backend/worker 共享 RWX PVC |
| 会话记忆 | Redis TTL 状态只保存摘要、实体和 chunk ID；长期事件进入 Mongo TTL 集合 |
| 限流降级 | Ingress 限流；部门服务失败时使用共享检索降级并标记 degraded departments |
| 连接池 | motor 异步 MongoDB + redis.asyncio 连接池 |
| 预热 | 高峰前扩容 + 预加载热点 FAQ |

## 4. 可观测性

当前清单包含 Prometheus、Grafana 和 Prometheus Adapter；Loki/OpenTelemetry 尚未在仓库清单中落地。

- 指标端点：`/metrics`（prometheus_client）
- 部门 HPA 指标：`wenshu_dept_agent_inflight`
- 问答指标：`wenshu_query_latency_seconds`、`wenshu_answer_adoption_total`、`wenshu_skill_trigger_total`
- pi 执行指标：`wenshu_pi_agent_execution_total{agent,status}`，可区分 success/fallback/error/disabled
