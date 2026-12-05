# 海洋牧场监测管理平台

养殖企业登记养殖区、记录水质检测与投喂数据，追踪鱼苗投放到收获的全周期。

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
| 养殖区登记 | `aquafarm` | 养殖区 | 海域编号、养殖品种、投放密度 |
| 水质检测 | `water_test` | 水质记录 | 监测点位、pH值、溶解氧 |
| 投喂记录 | `feed_log` | 投喂批次 | 饲料类型、投喂量、投喂时间 |
| 鱼苗投放 | `fry_batch` | 鱼苗批次 | 鱼苗品种、投放数量、来源苗场 |
| 收获批次 | `harvest` | 收获批次 | 收获日期、养殖区、出塘规格 |
| 设备维护 | `equip_maint` | 养殖设备 | 设备名称、安装位置、型号 |
| 疫病防治 | `disease_ctrl` | 防治记录 | 养殖区、病症描述、用药名称 |
| 环境观测 | `env_observe` | 环境数据 | 观测日期、气温、海风等级 |
| 人员排班 | `schedule` | 值班记录 | 值班日期、值班人员、负责区域 |
| 销售合同 | `sale_contract` | 销售合同 | 合同编号、收购商、品种 |
| 船只调度 | `ship_schedule` | 作业船只 | 船名、船号、作业类型 |
| 环境评估 | `env_assess` | 评估报告 | 评估日期、评估区域、评估指标 |
| 溯源链 | `trace_link` | 溯源码 | 产品批次、溯源码、养殖区 |
| 巡塘记录 | `patrol` | 巡塘日志 | 巡塘日期、巡塘区域、异常现象 |
| 饲料采购 | `feed_purchase` | 采购记录 | 采购日期、供应商、饲料类型 |
| 质量检测 | `quality` | 质检报告 | 检测日期、检测批次、检测项目 |
| 证照管理 | `certificate` | 资质证照 | 证照名称、发证机关、有效期 |
| 亲本管理 | `parent_fish` | 亲本档案 | 亲本编号、品种、来源 |
| 成本核算 | `cost_calc` | 成本科目 | 科目名称、费用类型、金额 |
| 合规检查 | `audit_check` | 检查记录 | 检查日期、检查部门、检查内容 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 整改闭环（东区 E5 · P1/P2 现场验收联单）

环境评估 `env_assess` 的 E5 申请（id=6，联单号 `XCYS-E5-20261205-01`）挂接合规检查
`audit_check` 的 E5 记录（id=6），由独立的整改闭环领域服务
`backend/app/services/remediation.py` + `backend/app/routers/remediation.py` 承载：

- 两个取样点 **P1 / P2** 各自经过「收证 → 真实验签 → 经办结论」三道闸门；
  P1 种子数据已完成（证据号 `EV-E5-P1-20261204-0001`，含真实 PNG 照片与 HMAC-SHA256 签名），
  P2 初始待补报。
- 照片上传只代表**收证**（`sign_status=待验签`）；验签由验收端出签或离线复核终端回填，
  所有 `signature_valid` 都由 `app/remediation_support.py` 重新计算 HMAC 并恒定时间比对，
  列表展开、证据查询、结案校验三处共用同一套真实验签结果。
- 同一评估 + 同一点位 + 同一内容哈希（或同一幂等键）的重复提交（含中断后重交）
  只生成**一个证据号**，`first_accepted_at` 为第一次受理时间且不可变，每次提交记入 `upload_attempts`。
- 证据与评估/点位强绑定：P1 的证据不能用于关闭 P2；结案时逐点校验证明归属与签名。
- 检查负责人可先提交结案请求（`/close-request`）；若 P2 未完成，请求登记为
  `等待点位完成`，响应给出 `return_to=/remediation/cases/E5` 与交接对象
  （现场经办人黄志强补证/结论；`OFFLINE-TERM-E5-01` 离线终端回填或合规接班周明领取验签任务），
  班组看板 `/api/remediation/board` 的 `who_still_needs_action` 列出谁还需操作。
- 合规人员在检查记录上执行动作 `办理结案`（`POST /api/audit_check/6/actions`）或直接调用
  `POST /api/remediation/cases/E5/receipt`：仅当 P1、P2 都有经办结论且两份点位证明验签通过，
  才签出**整改闭环回执**（`ZGHB-E5-*`，回执本身带 HMAC 签名），并在独立事务中把
  `audit_check` 记录同步为 `已确认 / 已闭环`、写入回执编号，使其离开合规待办。
- 已完成的 P1 随时可通过 `GET /api/remediation/evidence/EV-E5-P1-20261204-0001/photo`
  取回当时的实际照片字节。

主要接口（同时挂载于 `/api/remediation`、`/api/rectification`、`/api/closed_loop` 前缀）：

```text
GET  /api/remediation/cases                 案件列表（含两点闸门摘要）
GET  /api/remediation/cases/E5              原申请详情：对照 P1/P2 已验结果与现场证据
GET  /api/remediation/board                 班组待办与“谁还需操作”
GET  /api/remediation/compliance-todo       合规待办与各案就绪状态
POST /api/remediation/cases/E5/points/P2/evidence   收证（JSON base64 或 multipart 照片，自动去重）
POST /api/remediation/uploads               上传会话（可标记 interrupted 模拟中断）
POST /api/remediation/uploads/{id}/complete 断线续传完成
GET  /api/remediation/evidence/{no}         证据详情（实时 signature_valid）
GET  /api/remediation/evidence/{no}/photo   实际照片字节
GET  /api/remediation/evidence/{no}/manifest
GET  /api/remediation/evidence/{no}/verify  实时真实验签校验
POST /api/remediation/evidence/{no}/sign    验收端出签并自验
POST /api/remediation/cases/E5/points/P2/verify
POST /api/remediation/terminals/{tid}/backfill       离线终端回填（提交 HMAC 签名，服务端重算校验）
POST /api/remediation/tasks/{id}/claim      合规接班领取核验事项
POST /api/remediation/cases/E5/points/P2/conclusion  对照整改要求出具经办结论
POST /api/remediation/cases/E5/close-request          检查负责人结案请求（竞态先到/交接）
POST /api/remediation/proofs/validate       单独校验点位证明归属与签名
POST /api/remediation/cases/E5/receipt      合规办理结案、签出闭环回执并同步合规待办
GET  /api/remediation/receipts/{receipt_no}
```

前端入口为侧边栏「整改闭环(E5)」（`/remediation` 与 `/remediation/cases/:caseRef`，
`frontend/src/views/RemediationView.vue`）；环境评估 id=6、合规检查 id=6 的通用工作台行内
也有「现场验收联单 / 整改闭环回执」深链回到该原申请页。

端到端剧本自检脚本（独立临时库，不参与 pytest 收集）：

```bash
cd backend && .venv/bin/python scripts/e5_scenario_check.py
```
