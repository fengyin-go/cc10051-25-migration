# 主数据治理与参考数据管理平台

覆盖主数据抽取、标准化清洗、去重合并、金记录发布与下游订阅分发的治理平台

这是一个前后端分离的管理平台：前端 Vue 3 + Vite + TypeScript，后端 FastAPI（Python）。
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

健康检查：`curl http://127.0.0.1:8021/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5201/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8021`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 源系统登记 | `source_system` | 源系统 | 系统标识、系统名称、数据域 |
| 主数据实体 | `entity_model` | 实体定义 | 实体编码、实体名称、唯一键规则 |
| 记录抽取作业 | `record_extract` | 抽取作业 | 作业名称、源系统、实体编码 |
| 标准化清洗 | `std_cleanse` | 清洗规则 | 规则名称、实体编码、清洗阶段 |
| 重复检测器 | `dup_detect` | 检测结果 | 检测批次、实体编码、候选组数 |
| 金记录合并 | `golden_merge` | 合并任务 | 合并任务、实体编码、候选组 |
| 金记录发布 | `golden_publish` | 发布批次 | 发布批次、实体编码、金记录数 |
| 下游订阅方 | `subscriber_mgr` | 订阅方 | 订阅方标识、订阅实体、分发格式 |
| 分发任务 | `dist_task` | 分发批次 | 分发批次、订阅方、记录范围 |
| 血缘关系图 | `lineage_graph` | 血缘边 | 血缘边标识、上游节点、下游节点 |
| 质量规则库 | `quality_rule` | 质量规则 | 规则名称、实体编码、检查维度 |
| 质量报告 | `quality_result` | 质量结果 | 报告批次、实体编码、检查总数 |
| 合并复核队列 | `merge_review` | 复核记录 | 记录编号、候选组、复核结论 |
| 版本回滚器 | `version_rollback` | 回滚任务 | 回滚任务、目标版本、回滚原因 |
| 同步游标 | `sync_cursor` | 游标记录 | 源系统、实体编码、游标值 |
| 标识交叉映射 | `id_cross_map` | 交叉映射 | 映射批次、源系统标识、金记录标识 |
| 分发回执中心 | `dist_receipt` | 回执记录 | 回执编号、分发批次、订阅方 |
| 实体变更审批 | `model_change` | 变更单 | 变更单号、实体编码、变更内容 |
| 治理看板数据 | `stats_overview` | 统计快照 | 统计时间、实体编码、金记录数 |
| 参考数据管理 | `ref_data_mgr` | 参考数据集 | 数据集编码、数据集名称、码值条目 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 每个模块仍保留独立`backend/app/services/<模块>.py`；纯前端保留
  `frontend/src/domain/<模块>.ts`，用于承载真实业务差异并维持36题位容量。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 质量评分单位迁移（quality 子域）

解决存量质量报告里「小数字符串（`0.90`、`1.00`）与百分数（`100.00%`、`88%`）并存」、
看板用字符串比较把满分误判越界、以及把质量评分错当重复率统计的问题。

### 设计要点

- `backend/app/quality/units.py`：带单位数值指标 `MetricValue`，单位只有 `ratio`(0~1)
  与 `percent`(0~100，带 `%`)，显式解析、显式换算，**禁止从展示字段猜单位**；
  `1.00(ratio)` 与 `100.00%(percent)` 规范化（canonical=ratio）后等价。
- `backend/app/quality/migration.py`：存量迁移器。无法识别的格式保留原值并记录失败原因，
  报告仍可按原编号打开；重复回填幂等，同一份原数据只确认一笔审计（`attempts` 累加）。
- `backend/app/quality/corrections.py`：评分更正台账（append-only）+ 部署模式
  （`v2_metric` / `v1_legacy`）。新版应用显式带单位提交，旧读入口提交旧字符串，
  受理瞬间显式解析，回执写明归一化值、受理模式与「回滚后能否由旧版使用」。
- `backend/app/quality/dashboard.py`：治理看板。质量评分与重复率**独立来源、独立字段、
  独立阈值**；全部比较走数值口径，`100%` 是合法上边界，不再越界。
- `backend/app/quality/readmodel.py`：按部署模式打开报告。新列（带单位）与旧展示列双写，
  回滚后旧版应用按原编号读旧列，详情说明数据能否由旧版使用，原报告始终保留。

### 主要接口（前缀 `/api/quality-migration`）

| 接口 | 说明 |
| --- | --- |
| `POST /scenario/bootstrap` | 写入 0.90 / 100.00% / 1.00 / 不明格式 演练数据 |
| `POST /migrate` | 全量迁移（幂等），或 `{report_id}` 单条回填 |
| `GET /audits`、`GET /audit/{id}` | 迁移审计（含失败原值与原因、回填次数） |
| `POST /cutover`、`POST /rollback` | 部署切换到 v2 / 模拟回滚到 v1，全程留痕 |
| `GET /reports/{id}` | 按原编号打开报告，视图随部署模式切换 |
| `POST /reports/by-unit` | 按原报告 + 当时单位（ratio/percent）查询 |
| `POST /corrections/v2` | 新版应用显式带单位的评分更正 |
| `POST /corrections/legacy` | 旧读入口旧字符串更正（受理即解析，回执说明回滚可用性） |
| `POST /dashboard/snapshot` | 按带单位指标刷新看板快照 |
| `POST /dashboard/boundary` | 按数值指标查边界（如 100% 满分是否越界） |
| `GET /dashboard/legacy-chart/{entity}` | 旧图表读入口（字符串列 + 单位说明） |

### 验证

```bash
make test       # 后端单元/回归测试（标准库 unittest）
make scenario   # 端到端演练：迁移→迟到 88% 更正→切换/回滚→100% 边界→旧版可用性
```

前端「质量评分迁移控制台」（导航：质量评分迁移控制台）提供上述流程的可视化操作。

领域：数据工程
子方向：数仓与数据湖
