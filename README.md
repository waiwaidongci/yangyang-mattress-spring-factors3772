# 床垫弹簧台架误差因子

宜岸寝具厂两套压缩台的抽测班的纯后端工作流。同一床垫在中心和侧沿做往复试压，打包前需区分弹簧整体回弹差、侧沿偏软和单表噪声。逐项设限会丢失多测点共有偏差，六种量纲也不方便人工同屏比较。交接可读的因子载荷、唯一路测量噪声、得分与最大剩余误差测点。

## 本机启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18272/healthz
curl --fail http://127.0.0.1:18272/api/workflow
```

直接访问 API 使用端口 19272，通过网关使用 18272，PostgreSQL 映射至 17772。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `spring-load-bench-q14.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-mattress-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/spring-bench-loads` 定位 `spring-load-bench-q14.csv`。自有批次通过 `POST /api/spring-bench-loads` 以名称和 JSON 行导入。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。该结果的 `handoff.review_ids` 列出待复核项。
5. 审核员检查 极大似然因子分析 指标 `holdout_rmse_z`。门槛为 ≤ 0.7，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18272/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-mattress-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 业务发布接口

审批通过后，`GET /api/runs/{id}/release/spring-factor-axes` 发布床垫弹簧台架误差因子的交接结果，主字段为 `factor_1`。
参数 `mode=all|routine|review` 用于筛选，`limit` 和 `offset` 用于分页。可通过 `fields=id,factor_1` 选择交付字段。
按 `worst_channel` 返回分组数量和复核数，可把 `group_totals` 中的键传给 `group` 取得组内分页。
响应包含原始观测批次 SHA-256，便于下游追踪。

## 供应商留出误差报告

审批通过的因子报告可向供应商发出留出（holdout）残差。每张参评床垫只计一次，取其六个测点的残差；分组可选压缩台 `bench`、规格 `spec` 或两项交叉 `cross`，每组返回平方和 `sum_squares`、床垫张数 `sheet_count` 与均方根 `rmse`（按张数×6 个测点计）。交叉组不足 5 张的不单发，台架与规格边缘组不受该门槛限制。观测行需同时提供 `bench` 与 `spec`（两者同时为空则该床垫不参与供应商分组）。

1. 审核员通过 `POST /api/suppliers` 登记供应商，`GET /api/suppliers` 分页查看。
2. 先 `GET /api/runs/{id}/supplier-report/plan?supplier_id=...&dimensions=bench,cross` 预览拟发分组、该供应商已收覆盖 `received_coverage` 与安全分法 `plan`。
3. `POST /api/runs/{id}/supplier-report/dispatches` 发单，必须带 `Idempotency-Key`；重试沿用同一键，返回原单且不新增台账。请求体 `{"supplier_id":"...","dimensions":["bench","cross"]}`。
4. 若拟发分组与该供应商已收的同份报告分组能按覆盖范围加减（台架/规格边缘与交叉单元之间的平方和加减）拆出互不重叠的小组，服务自动改用保留最多组的安全分法（`plan_status=repartition`），拆出的组带 `add`、`subtract` 与覆盖单元 `cells`；无法干净拆分时返回 `409 dispatch_unsafe`，不发任何内容。
5. 并发发单按入账先后判定：同一报告/供应商的写入以咨询锁串行化，台账按 `created_at, id` 排序，重试不新增记录。
6. `GET /api/runs/{id}/supplier-report/dispatches?supplier_id=...` 按入账先后回读每次实际发出的范围与误差；`GET /api/supplier-dispatches/{dispatch_id}` 回读单据快照。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `center_n` | 0–900 |
| `edge_n` | 0–900 |
| `return_mm` | 0–100 |
| `side_sag_mm` | 0–80 |
| `damping_s` | 0–20 |
| `twist_deg` | -45–45 |
| `bench` | 可选，压缩台标识，1–24 字符，需与 `spec` 同时提供 |
| `spec` | 可选，床垫规格标识，1–24 字符，需与 `bench` 同时提供 |

调优字段为 `components`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。

本地开发可在宿主机运行 Python 3.11。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
