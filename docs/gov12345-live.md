# 12345 参赛版服务联调

## 配置与启动

1. 从项目根目录复制 `.env.example` 为 `.env`，设置 `GOV12345_MODE=true`、`STORAGE_MODE=mongo`、`SEED_DEMO_USERS=false`。填写独立随机的 `AUTH_SECRET`（至少 32 字符）、数据库口令和 `INTERNAL_API_TOKEN`。按部署说明为现有用户配置政务受理授权。
2. 启用 `PI_AGENT_ENABLED=true`，为 pi 容器设置模型服务凭据。Compose 将后端的 `PI_AGENT_URL` 指向 `http://pi-agent:8100`。政务 Harness 总超时默认 8 秒，pi 单步默认 1.5 秒，通过 `GOV12345_HARNESS_TIMEOUT` 和 `GOV12345_PI_STEP_TIMEOUT` 调整。pi 返回异常或单步超时时使用本地流程，整体超时提示人工处理。
3. 准备独立的 Milvus 2.6 服务，设置 `GOV12345_INSTALL_MILVUS=true`、`GOV12345_MILVUS_URI` 指向容器可访问的地址，填写相应的认证配置。政务候选集合使用 `gov12345_` 前缀，首次发布时按向量维度创建独立集合及 COSINE 索引。 [Milvus 2.6 Windows 部署](https://milvus.io/docs/v2.6.x/install_standalone-windows.md)
4. 向量链路调试可使用 `GOV12345_EMBEDDING_MODEL=hash`。语义检索在容器安装本地模型依赖（`GOV12345_INSTALL_LOCAL_EMBEDDINGS=true`）并挂载本地模型目录后，将 `GOV12345_EMBEDDING_MODEL` 设为容器内路径。文档向量与查询向量由同一配置产生。换模型时使用新集合并重建向量。
5. 执行 `docker compose up --build -d`。工作台在 `http://localhost:8080/hotline`，API 文档在 `http://localhost:8000/docs`。授权对象的字段见[部署说明](deployment.md#12345-政务坐席)。

## 从审核到可查询

以下接口在 `/api/v1/gov12345/policies` 下，使用各自账号的登录令牌。由管理员提交和发布，班组长使用另一账号独立审核，各自须拥有同一受理事项内的公开政策管理权限。

在 `backend/` 中，可用下列命令从本地 PDF、Word、HTML、Markdown 或文本文件生成待审核清单。`metadata.json` 填写 `assignment_id`、`policy`、`version` 和经人工核对的 `clauses`，字段定义在 API 文档的 `PolicyManifest` 中。`version.id` 使用不含斜杠的标识。脚本为解析后的文本计算 SHA-256 并写入新文件。

```powershell
python -m scripts.prepare_gov12345_policy policy.pdf metadata.json intake.json
```

| 步骤 | 请求 | 关键字段与状态 |
| --- | --- | --- |
| 提交 | `POST /intake` | `assignment_id`、`policy`、`version`、`source_text`、`clauses`。`source_text` 为 UTF-8 来源文本，`source_sha256` 与原文本对应，条款必须逐字出现在快照中。进入 `in_review`。 |
| 核对 | `GET /intake/{version_id}?assignment_id=...` | 核对官网 HTTPS 链接、原文、条款位置和适用日期。 |
| 决策 | `POST /intake/{version_id}/review` | `assignment_id`、`approve`、`verified_official_source`。批准时确认已核对官方来源。 |
| 发布 | `POST /intake/{version_id}/publish` | `assignment_id`。写入事实记录与候选向量成功后切换当前版本。索引失败时保留原版本，可重试。 |
| 引用 | 工作台或 `POST /api/v1/gov12345/interactions` | 同一受理事项查询文号或条款。核对引用版本，确认越权和旧版本无法进入答复。 |

提交的原文须经来源及公开性审核。发布链路目前接收带来源快照的结构化清单，政策版本和条款原文分别持久化。索引仅存条款 ID 和向量。

## 会话与反馈复核

- 在同一会话中先问政策，再追问「依据呢？」或「原文呢？」。系统重新核验上一轮的公开条款。切换受理事项或新建会话后，重新提供政策名称或文号。
- 坐席或质检提交负向反馈时可提供原因。未提供原因时，系统从结构化的执行结果判断候选原因。查无证据同时保留检索遗漏和知识缺口两种可能，供复核。
- 有权限的人员向 `POST /api/v1/gov12345/strategies/{assignment_id}` 提交 `{}`，按有效反馈生成候选，也可指定 `cause`。候选只允许限定的查询扩展与人工复核动作。回放触发、实际反馈、灰度分桶与回滚结果保存在策略与 Trace 记录中。

规模评测原始记录保留在[评测结果](gov12345-scale-results.md)。该记录使用离线 BGE 和内存环境。带真实模型服务、MongoDB 和 Milvus 的三方联调需要单独复跑并存档。
