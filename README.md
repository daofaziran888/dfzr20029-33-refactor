# 网络舆情智能预警平台

采集多源舆情数据，用本地文本分类模型判断情感倾向与预警等级，低置信度转人工研判。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 信息源管理 | `source` | 信息源 | 源名称、源类型、URL |
| 采集任务 | `crawl` | 采集任务 | 任务名称、信息源、关键词 |
| 舆情收录 | `inbox` | 舆情条目 | 标题、来源、URL |
| 情感模型 | `model` | 模型版本 | 模型名称、算法类型、训练样本数 |
| 情感分析 | `predict` | 分析结果 | 舆情编号、预测情感、置信度 |
| 预警规则 | `rule` | 预警规则 | 规则名称、触发条件、预警等级 |
| 预警事件 | `alert` | 预警事件 | 事件编号、舆情编号、预警等级 |
| 专题追踪 | `topic` | 专题 | 专题名称、关键词组合、创建日期 |
| 人工研判 | `review` | 研判记录 | 舆情编号、研判人、研判意见 |
| 复核任务 | `task` | 复核单 | 任务编号、舆情编号、复核原因 |
| 标签字典 | `label` | 标签 | 标签名称、标签类别、判定说明 |
| 关键词库 | `keyword` | 关键词 | 关键词、词性、权重 |
| 舆情报告 | `report` | 舆情报告 | 报告名称、报告周期、统计范围 |
| 趋势分析 | `trend` | 趋势数据 | 分析日期、话题名称、热度值 |
| 标注反馈 | `feedback` | 标注记录 | 舆情编号、原始预测、人工标注 |
| 模型重训 | `retrain` | 训练记录 | 训练编号、训练样本、训练日期 |
| 敏感词管理 | `sensitive` | 敏感词 | 敏感词、级别、启用日期 |
| 竞品分析 | `compete` | 竞品档案 | 竞品名称、监测关键词、最新动态 |
| 信源核验 | `verify` | 核验记录 | 信息源编号、核验日期、核验方式 |
| 监控面板 | `dashboard` | 统计指标 | 统计日期、指标名称、指标值 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 工作台使用

分类器在本机用带标签的反馈样本构建 TF-IDF 向量，按余弦相似度寻找邻近样本。样本不足或类别分数接近时转人工复核，复核记录会进入后续预测。无需模型密钥。

## 前端故障诊断移交（对外协作包）

前端故障需要外部协作时，内部诊断构建自带**含完整源码正文的隐藏映射**（标准场景固定 **14 个源码条目**），不能把全文直接交给接收方。`app/handoff/` 子系统在同一正式版本上用同一源码产出两套构建，并按受众生成隔离的协作包：

- **默认构建**：只产出发布资源（`index.html` / JS / CSS）与 SHA-256 摘要，`sourcemap: false`。
- **诊断构建**：开启隐藏映射（`hiddenMap: true`），`diagnostic-map.json` 含 14 个源码条目正文与堆栈→源码行映射，仅私有凭据可下载。
- **对外协作包**（`external` / `projection`）：含 `MANIFEST.json`、资源摘要、故障定位与映射投影（只有路径/行号/摘要，**源码正文数量为 0**，递归扫描嵌套资料），以及兼容发布 `3.1.4` 的同一位置对照；包内同时打入默认构建产物供接收人复算摘要。
- **私有诊断包**（`private`）：含完整隐藏映射与 `diagnostic/sources/` 下 14 个原文件，绑定唯一中标协作单。

标准场景数据（首次启动自动播种，`POST /api/handoff/reset` 可重建）：

| 发布号 | 正式版本 | 说明 |
| --- | --- | --- |
| `REL-2026-1208-01` | `3.2.0` | 故障发布，14 源码条目，故障点 `src/views/CheckoutView.vue` 的 `form.coupon.trim()` |
| `REL-2026-1021-02` | `3.1.4` | 兼容发布，同一逻辑位置有 `(form.coupon || '').trim()` 兜底 |

两份协作单各带可验内部授权：

| 协作单 | 流程 / 受众 | 授权令牌 |
| --- | --- | --- |
| `COLLAB-OEM-20261208-01` | 原厂堆栈核查 / `oem` | `HAT-OEM-STACK-20261208-01` |
| `COLLAB-MAINT-20261208-01` | 兼容位置对照 / `maintenance` | `HAT-MAINT-COMPAT-20261208-01` |

### 接口（同一组路由挂载在 `/api/handoff`、`/api/collab`、`/api/diagnostic`，支持清单另挂 `/api/support`）

- `GET /api/handoff/catalog`：场景与接口目录；`POST /api/handoff/reset`：重置标准场景；`GET /api/handoff/integrity`：零源码自检。
- `GET/POST /api/handoff/releases`、`GET /api/handoff/releases/{key}`（`key` 可传发布号或版本，**严格解析，缺失返回 404，绝不跨版本充数**）。
- `GET /api/handoff/releases/{key}/sources[?include_content=true]`、`GET .../sources/{entry_id}/content`：按版本找原文件。
- `POST /api/handoff/releases/{key}/builds`：用同一源码重建默认+诊断构建；`GET .../builds`、`GET /api/handoff/builds/{id}?include_map=true`。
- `POST /api/handoff/releases/{key}/claims`（body 带 `ticket_id` 与 `token`，或 `Authorization: Bearer ...`）：领取诊断槽位；`POST .../arbitrate`（别名 `/allocate`、`/slot/allocate`）：发布服务按领取顺序仲裁，**本轮配额 1，只发一份 `HCRED-*` 私有凭据**，先到单中标，其余单转为 `awaiting_countersign` 并自动取得公众投影。
- `GET /api/handoff/releases/{key}/slot`：轮次、配额、中标单与全部领取记录。
- `GET/POST /api/handoff/tickets`、`GET /api/handoff/tickets/{id}`（含授权/凭据/时间线）、`GET .../ranges`（实际取得的定位范围与继续补核方）。
- `POST /api/handoff/tickets/{id}/stop|start|service`：停/恢复一侧服务；`.../rollback` 在发布级；`POST /api/handoff/releases/{key}/rollback`（可带 `to` 兼容发布号，目标必须存在）；`POST .../reopen` 或 `POST /tickets/{id}/reopen`：回滚后重开两单。
- `POST /api/handoff/tickets/{id}/countersign`（候补签，不增发私凭据）、`.../continue`（登记继续补核）。
- `GET/POST /api/handoff/authorizations`、`POST /api/handoff/authorizations/{id}/revoke`；`GET /api/handoff/claims`、`POST /api/handoff/claims/{id}/revoke`（撤领取权，私件归属仍锁定原中标单）。
- `POST /api/handoff/deliveries`（别名 `POST /packages/export`）：按 `audience`（`external`/`oem`/`maintenance`/`private`）与 `ticket_id` 打包，**每次导出只含所选受众文件**，并回写 `GET /api/handoff/support-items`（别名 `/support-list`、`/api/support/items`）支持清单，每项带独立受众。
- `GET /api/handoff/deliveries/{id}/download[?token=...]`、`GET /api/handoff/receipts/{receipt_token}/download`、`GET /api/handoff/package/download?release=&audience=&ticket_id=&token=`、`GET /api/handoff/releases/{key}/package`：下载 ZIP；响应头 `X-Source-Body-Count` 标明包内源码正文数。
- `GET /api/handoff/audit`：交付、授权收回、拒绝下载、回滚、重开等审计，回滚后仍可查交付的具体版本与包摘要。

### 授权与签收规则

私有包下载在**请求时实时校验**：令牌可以是协作单授权令牌、中标凭据令牌或中断前的签收令牌；一旦授权被收回、领取权被撤或凭据失效，私有下载返回 `401/403`（`AUTH_REVOKED` / `CLAIM_REVOKED` / `CREDENTIAL_REVOKED` 等），旧签收不能恢复私有副本；公开包与既有公开持有人的读取范围不受影响。

### 界面与测试

- 静态协作台（Vite `public/` 直接提供，无需构建）：`http://127.0.0.1:5173/desk/handoff.html`，从 `/desk/index.html` 页头“诊断移交协作台”进入，可完成领取仲裁、分包下载、停服务、回滚、重开、撤权与审计查看。
- 端到端场景测试：`cd backend && .venv/bin/pytest tests/test_handoff_flow.py -q`（使用独立临时 SQLite，不污染标准场景）。

