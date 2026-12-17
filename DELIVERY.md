# 12345 热线政策助手 · 交付说明

| 路径 | 内容 |
| --- | --- |
| `backend/app/gov12345/` | 政务领域模型、政策事实核验、混合检索、Harness、坐席工单、审计和反馈策略 |
| `backend/tests/test_gov12345*.py` | 政务功能测试及双模式回归用例 |
| `web/src/app/hotline/` | 12345 坐席工作台页面 |
| `backend/evaluation/` | 合成功能评测、分层数据、运行报告及逐题结果 |
| `docs/` | 功能验收、部署、规模评测复现、迁移设计 |
| `docker-compose.yml`、`compose.hotline.yml`、`deploy/` | 本地全栈编排及部署配置 |
| `.env.example` | 本地运行的配置模板 |

验证从 [项目首页](README.md#快速验证) 的离线命令开始。本机演示从 [登录页](http://127.0.0.1:12345/) 打开政策问答和坐席工作台，具体授权、数据和启动条件见 [部署说明](docs/deployment.md#12345-政务坐席)。

源码包包含热线工作台、政策知识库、问答 Agent 和评测脚本。规模评测所需的模型及芜湖冻结语料路径由操作者提供。 [规模评测复现](docs/gov12345-scale.md)
