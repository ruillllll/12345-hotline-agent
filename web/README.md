# 12345 热线政策助手前端

基于 Next.js 15（App Router）+ React 19 + TypeScript 的聊天界面，与后端（Python FastAPI）**前后端分离**。

## 演示与政策管理

本机使用 `compose.hotline.yml` 配置时，在 [登录页](http://127.0.0.1:12345/) 使用授权账号登录。页面按账号分流，后端按当前事项核验操作权限。

| 本地账号 | 默认入口 | 操作 |
|---|---|---|
| `policy_admin` | [政策上传](http://127.0.0.1:12345/hotline/policies/upload) | 上传公开文件，确认来源、日期和条款，提交后等待独立审核。审核通过后发布。 |
| `policy_reviewer` | [政策审核](http://127.0.0.1:12345/hotline/policies/review) | 核对官方原文与适用范围，通过或驳回同一事项的提交。 |
| `hotline_operator` | [政策问答](http://127.0.0.1:12345/hotline/qa) | 选择受理事项，输入咨询，查看引用并在同一会话中追问。 |

其他政务账号从[坐席工作台](http://127.0.0.1:12345/hotline)进入，可查看受理建议和工单草稿。[政策管理](http://127.0.0.1:12345/hotline/policies)按授权展示操作。
详见[前端页面使用指南](../design_files/12345-前端页面使用指南.md)与[服务联调说明](../docs/gov12345-live.md)。

## 通用问答与管理

- 通用账号登录后按角色进入问答页或管理后台。通用问答调用 `/api/v1/chat`，支持查看引用、会话清空与服务状态。
- 管理后台（`AdminDashboard`）：
  - 总览：Loop 渐进退出进度（人在环中/环上/环外）与阶段说明
  - 部门管理 · 文档入库：新建部门、上传文档、3.2 Pipeline 八阶段可视化
  - 审核中心：审核单逐题判定、部门正确率与退出进度
  - Loop 流程 · Skill 进化：五阶段循环、Skills/Hooks/Rules、badcase→rubric 规则
    - 手动 Loop 自动跟踪异步作业并展示结构化结果，不再只返回 `job_id`
    - 可执行基线 Skill + 自动挖掘 Skill 的工作流、灰度、版本和指标卡片
  - 部门子 Agent：各 Agent 栈（Orchestrator/Intent/Retrieval/Answer/Verifier）可视化
- `/api/*` 经 Next.js rewrites 代理到 Python 后端（无需额外 nginx）

## 目录结构

```
web/
├── src/
│   ├── app/                # App Router，hotline/ 下有坐席工作台、qa 和 policies
│   ├── components/         # Login / Chat / AdminDashboard + admin/ 各面板
│   │   └── admin/          # Overview / Dept / Review / Loop / Insights / Agent
│   └── lib/                # 登录分流、鉴权令牌与政策接口封装
├── scripts/                # 三角色浏览器烟测与 Loop 页面烟测
├── next.config.mjs         # rewrites 代理 + standalone 输出
├── Dockerfile
└── package.json
```

## 运行

### Docker（推荐，见根 docker-compose）

访问 http://localhost:8080 （Next.js 反代 `/api` 到 `backend:8000`）。

### 本地开发

```bash
cd web
npm install
BACKEND_URL=http://localhost:8000 npm run dev   # http://localhost:3000
```

### 生产构建

```bash
npm run build && npm start
```

## 环境变量

| 变量 | 说明 | 默认 |
|---|---|---|
| `BACKEND_URL` | Python 后端地址（rewrites 目标） | `http://localhost:8000` |
