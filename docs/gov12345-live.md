# 12345 热线政策助手服务联调

## 演示入口

以下为本机热线演示地址。标准部署请将地址替换为对应服务器和端口，默认使用 8080。服务启动后访问[登录页](http://127.0.0.1:12345/)。已有政策的环境可以直接使用坐席账号查询文号或条款，再追问「依据呢？」并展开引用。新环境先按下表完成政策发布。

| 操作 | 账号与页面 | 预期结果 |
|---|---|---|
| 提交公开政策文件 | `policy_admin` · [政策上传](http://127.0.0.1:12345/hotline/policies/upload) | 选择管理事项，核对原文和条款后提交，记录显示「待审核」。 |
| 核对提交内容 | `policy_reviewer` · [政策审核](http://127.0.0.1:12345/hotline/policies/review) | 另一名授权人员核查官方来源、适用范围和日期，通过或驳回。 |
| 发布已通过的版本 | `policy_admin` · [提交记录](http://127.0.0.1:12345/hotline/policies/upload) | 发布成功后显示「已发布」。 |
| 查询条款和来源 | `hotline_operator` · [政策问答](http://127.0.0.1:12345/hotline/qa) | 使用同一授权事项，核对答复中的原文、版本和来源。 |

三个账号需要各自的受理授权。工单草稿和内部提交在[坐席工作台](http://127.0.0.1:12345/hotline)操作。

### 已有本地环境

使用现有 `.env.local` 与 `compose.hotline.yml` 的环境，请在项目根目录执行下面的命令，沿用原有本地账号和 MongoDB、Milvus 数据卷。该配置使用本机的 `data/demo-accounts.json`、`data/policy-prefill.json`、`data/milvus/embedEtcd.yaml` 和上述数据卷。仅开放本机前端 12345 端口。

```powershell
docker compose --env-file .env.local -f docker-compose.yml -f compose.hotline.yml up --build -d
```

该本机配置启用独立的热线账号与政策数据，仅供本机演示使用。需暂停时用 `docker compose --env-file .env.local -f docker-compose.yml -f compose.hotline.yml stop`，数据卷会保留。

**首次发布前的检查**

工作台只检索生效且已发布的政策。提交记录、来源归档、审核通过的记录均需发布后才能进入答复。若界面提示缺少可核验依据，请核对咨询范围、发布日期和生效时间。若提示服务暂不可用，可在后端日志中检查 Milvus 的 `collection not found` 错误。首次发布时，系统会按向量维度创建缺失的政策集合。空库联调也可以使用相同的字段和索引参数预建空集合，不需要导入模拟条款。

## 新环境配置与启动

1. 项目根目录没有 `.env` 时，从 `.env.example` 复制一份。核对 `GOV12345_MODE=true`、`STORAGE_MODE=mongo`、`SEED_DEMO_USERS=false`。填写独立随机的 `AUTH_SECRET`（至少 32 字符）、数据库口令和 `INTERNAL_API_TOKEN`。按部署说明为现有用户配置政务受理授权。
2. 启用 `PI_AGENT_ENABLED=true`，为 pi 容器设置模型服务凭据。Compose 将后端的 `PI_AGENT_URL` 指向 `http://pi-agent:8100`。政务 Harness 总超时默认 8 秒，pi 单步默认 1.5 秒，通过 `GOV12345_HARNESS_TIMEOUT` 和 `GOV12345_PI_STEP_TIMEOUT` 调整。pi 返回异常或单步超时时使用本地流程，整体超时提示人工处理。
3. 准备独立的 Milvus 2.6 服务，设置 `GOV12345_INSTALL_MILVUS=true`、`GOV12345_MILVUS_URI` 指向容器可访问的地址，填写相应的认证配置。政务候选集合使用 `gov12345_` 前缀，首次发布时按向量维度创建独立集合及 COSINE 索引。 [Milvus 2.6 Windows 部署](https://milvus.io/docs/v2.6.x/install_standalone-windows.md)
4. 向量链路调试可使用 `GOV12345_EMBEDDING_MODEL=hash`。语义检索在容器安装本地模型依赖（`GOV12345_INSTALL_LOCAL_EMBEDDINGS=true`）并挂载本地模型目录后，将 `GOV12345_EMBEDDING_MODEL` 设为容器内路径。文档向量与查询向量由同一配置产生。换模型时使用新集合并重建向量。
5. 执行 `docker compose up --build -d`。工作台在 `http://localhost:8080/hotline`，API 文档在 `http://localhost:8000/docs`。授权对象的字段见[部署说明](deployment.md#12345-政务坐席)。

## 在网页上传政策

1. 在坐席工作台点「政策管理」，或打开 `http://localhost:8080/hotline/policies`。用有政策提交授权的账号登录，选择事项后点「上传政策」。
2. 选择包含可提取文字的 PDF、Word（DOCX）、TXT、Markdown 或 HTML 文件，单个文件最多 5 MiB，PDF 最多 100 页。扫描件需先 OCR。上传页会预填正文明确标注的发布机关、文号和日期，核对原文、条款和表单并补全剩余必填项后，再提交审核。
3. 切换为同一事项的审核账号，点开提交记录，核对官网和条款后通过或驳回。
4. 切回提交账号，打开已通过的记录并点「发布政策」。发布要求 Milvus 候选索引已配置并可用。坐席可按相同事项查询现行且在生效期内的政策。

部署时可配置 `GOV12345_POLICY_UPLOAD_CATALOG` 指向只读 JSON 目录文件，以原始上传字节的 SHA-256 为键，关联已有来源编号、标题和官网链接等字段。匹配时显示来源编号，预填字段仍可修改。生效日期应以有明确施行日期的来源为准。

本地开发可用下面的命令初始化独立上传和审核账号。将示例值替换为部署上实际使用的授权范围和事项，可重复使用 `--level` 指定层级。口令只在账号创建时显示一次。

```powershell
docker compose exec -T backend python -m scripts.bootstrap_gov12345_policy --assignment-id local-policy --region local-region --business-line local-line --department local-department --matter local-policy --level county
```

该脚本创建或核对 `policy_admin` 和 `policy_reviewer`，不会新建 `hotline_operator`。已有符合条件的坐席账号时，可追加 `--grant-operator` 授予同一范围的坐席权限。已使用本地组合配置时，命令中的 `docker compose` 也应带上同一套 `--env-file` 与 `-f` 参数。

## 从审核到可查询的接口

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
