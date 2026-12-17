# 12345 热线政策助手架构

## 热线演示与源文件

先用[政策管理](gov12345-live.md#在网页上传政策)上传、独立审核和发布原文，再从坐席端查询条款。热线问答和通用问答使用不同入口，登录共用鉴权接口。完整说明见[技术方案](../design_files/12345-技术方案.md)和[代码解读](../design_files/12345-代码解读.md)。

| 入口 | 核心模块 | 作用 |
|---|---|---|
| `/hotline/policies`、`/upload` 与 `/review` 子页 | `gov12345_policy.py`、`policy_upload.py`、`policy_ingest.py` | 解析来源、核对条款、独立审核并发布可查询版本。 |
| `/hotline/qa` | `gov12345.py`、`workbench.py`、`harness.py` | 按受理事项调用 `POST /api/v1/gov12345/interactions`，返回答复、引用或人工复核提示。 |
| `/hotline` | `workbench.py` | 查询证据、编辑工单草稿、确认修订并提交到系统内部待分办状态。 |

热线实现位于 `backend/app/gov12345/`，接口文件位于 `backend/app/api/routes/`。启用 pi 时，`GovPiSteps` 分步调用模型完成意图判断、改写、证据选择和支持性核查。Python 控制授权、检索、政策版本与核验。

## 12345 政务 Harness 与反馈闭环

```mermaid
flowchart LR
    I[Intent] --> P[CompliancePrecheck]
    P -->|政策或指南| W[Rewrite]
    W --> R[Retrieval]
    R --> A[Answer]
    A --> V[Verify]
    V --> T[RouteOrTicketDraft]
    P -->|投诉举报等| T
    P -->|紧急或受理边界| C[CompliancePostcheck]
    T --> C
    C --> D[坐席复核与内部提交]
    D --> F[结构化反馈与脱敏决策 Trace]
    F --> K[Skill Hook Rule 候选]
    K --> B[历史决策探针回放]
    B --> G[稳定哈希灰度]
    G --> M[人工评价与安全指标]
    M -->|通过并经管理员发布| X[后续执行路径]
    M -->|安全失败或质量下滑| Y[自动回滚到基线]
    X --> W
```

所有策略复用请求原有权限与事实核验。查询扩展影响召回，答复复核 Hook 可转人工，
转办复核 Rule 可撤回自动建议。Trace 只保留结构化决策、引用标识和 Verifier 结果。
回放由历史决策重建受控探针，使用当前事实和权限运行，不加载原工单正文。

## 1. 通用问答服务拓扑

```
┌────────────┐   REST /api/v1   ┌──────────────────────────┐
│ Next.js     │ ───────────────► │ Python Orchestrator/API  │
└────────────┘                  └───────────┬──────────────┘
                              控制平面      │        Agent 执行
                                           ├──────────────► pi Runtime
                                           │ 并行 HTTP
                         ┌─────────────────┼─────────────────┐
                         ▼                 ▼                 ▼
                  dept-agent-jwc    dept-agent-cwc    dept-agent-*
                         └─────────────────┬─────────────────┘
                                           ▼
                               MongoDB + Redis Stream
```

## 2. 五层架构 → 代码映射

| 层 | 设计组件 | 代码位置 |
|---|---|---|
| L1 接入层 | API Gateway / REST / Web | `backend/app/api/`、`web/`（Next.js） |
| L2 Harness 协同层 | Orchestrator / Intent / Rewriter / Retrieval / Answer / Verifier / Feedback | `backend/app/harness/` |
| L3 Loop 进化层 | Loop Engine / Skill Miner / Hook / Rule / 策略实验 | `backend/app/loop/` |
| L4 数据与检索层 | MongoDB / Vector / Embedding / BM25 / Reranker | `backend/app/pipeline/`、`backend/app/retrieval/`、`backend/app/storage/` |
| L5 基础设施层 | Docker / K8s / Redis / Monitoring | `deploy/`、`docker-compose.yml` |

## 3. 通用问答请求的数据流

1. `web` 调 `POST /api/v1/chat`（Next.js rewrites 代理到 backend）。
2. `backend/app/harness/orchestrator.py` 构建动态策略与记忆上下文，掌握唯一控制权。
3. Python 固定 DAG 调用 pi Runtime 执行 Intent、Rewrite、Answer、Verify；pi 不可用时回退 Python 本地实现。
4. 部门 Agent 通过 `DEPT_ID` 强制隔离，只访问自身文档；跨部门请求允许部分成功并返回失败部门。
   全局 Orchestrator 会把经过治理和预算裁剪的记忆上下文透传给部门 Agent，保持多轮实体一致。
5. MongoDB 保存共享向量、策略版本、实验分桶和执行结果；Redis Stream 承载入库、反馈与 Loop 作业。
6. 手动 Loop 通过持久作业记录阶段进度和结构化结果；Web 自动轮询，而不是把入队 `job_id` 当成执行报告。

## 4. 事实平面与五个记忆平面

```text
active documents/chunks（事实）
          │
          ▼
MemoryContextBuilder
  ├─ Redis 会话工作记忆
  ├─ conversation_events/summaries 情景记忆
  ├─ user_memory_items 用户语义记忆
  ├─ org_memory_items 组织知识记忆
  └─ Skills/Hooks/Rules/Experiments 程序性学习记忆
```

官方事实权威最高。组织记忆只能帮助召回，系统必须重新验证其 `doc/chunk/version` 并把原始 chunk
加入证据集；用户偏好和会话摘要不能成为制度引用。上下文使用情况写入 `memory_usage` 并关联 trace。

## 5. 控制平面与执行平面

- Python 是唯一控制平面，保证权限、事实、记忆和策略只有一个事实来源。
- `services/pi-agent` 是统一 Agent 执行平面，执行 Intent/Rewrite/Answer/Verify/Reflect。
- Python 传入已经治理的 prompt、官方 chunks、动态 Rules、allowed tools 和阶段超时。
- pi 不读 MongoDB、不决定 `dept_id`、不发布策略；调用失败时 Python 自动降级。
- `loop/default_skills.py` 提供三条可执行基线 Skill；自动挖掘 Skill 与其共用版本、灰度和 outcome 治理。

## 6. 职责边界

- **Python 后端**：确定性逻辑 —— 文档解析/切片/向量化、混合检索、存储、对外 API、冲突检测、鉴权、人工审核 Loop。
- **pi-agent**：概率性推理执行 —— Agent loop、模型调用、结构化输出和白名单 tool calling。
- **web** 提供登录、热线政策问答、政策管理、工单处理和通用管理后台，通过 REST 与后端通信。

## 7. 鉴权与人工审核

- `backend/app/auth.py` 负责用户身份和 HMAC Token。通用管理员可绑定 `dept_id`，热线操作另行核对事项授权。
- `backend/app/review/review_engine.py`：新文档自动出题 → 系统作答 → 审核单 → 累计正确率 → 部门渐进退出（人在环中→环外）。
- `backend/app/api/deps.py`：`require_user` / `require_admin` / `scope_dept` 鉴权依赖；管理端接口均要求管理员角色，
  部门管理员（`dept_id` 非空）数据隔离，系统管理员（`dept_id` 空）看全部。

## 8. 自动部门路由（DeptRouter）

- `backend/app/harness/agents/dept_router.py` 根据通用问答内容匹配部门。
  策略：关键词精确匹配（`DEPT_KEYWORDS`，可解释）→ LLM 语义路由 → 全部部门兜底。
  返回 `{dept_ids, dept_names, matched_by, confidence, reasons}`。
- `Orchestrator.answer()` 在用户未指定 `dept_ids` 时先调用 `DeptRouter.route()`，将路由结果透传给 Python DAG，
  并在响应中返回 `route` 字段，前端据此展示「自动路由到 XX 部门」。
