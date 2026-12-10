# 经营看板 + 问答服务

运营内部用的问答服务：一条线查销售数据库，一条线查公司知识库。
Python 3.12，依赖 `fastapi` / `uvicorn` / `httpx` / `pydantic`，测试用 `pytest`。
依赖清单、锁文件和虚拟环境都交给 `uv` 管，见下面「依赖与环境」。

## 跑起来

只需要 `uv` 和 `make`。Python 3.12 由 uv 按 `.python-version` 准备，不用预先装。

```bash
make setup      # uv sync：按 uv.lock 建 .venv 并装依赖（含 pytest）
make rebuild    # 重建清洗表与检索索引
make run        # 起服务，默认 http://127.0.0.1:8000
make test       # 跑测试
```

换一套数据或知识库：

```bash
make rebuild DATA_DIR=/path/to/data KB_DIR=/path/to/knowledge_base
```

`DATA_DIR`、`KB_DIR`、`VAR_DIR`、`FEEDBACK_DIR` 也可以直接作为环境变量传给 `make run`。

## 依赖与环境

真源是 `pyproject.toml` 和 `uv.lock`；`requirements.txt` 是 `uv export` 出来的产物，别手改。

| 想干什么 | 命令 |
|---|---|
| 装运行依赖 | `uv add <包名>` |
| 装开发依赖 | `uv add --dev <包名>` |
| 删依赖 | `uv remove <包名>` |
| 按锁文件对齐环境 | `uv sync`（或 `make setup`） |
| 跑任意命令 | `uv run python -m kbqa.rebuild` |
| 只升级某一个包 | `uv lock --upgrade-package <包名>` |
| 重新导出 requirements | `uv export --format requirements-txt --no-dev > requirements.txt` |

几条约定：

- **Python 版本**：`.python-version` 是 `3.12`，`requires-python` 是 `>=3.12`。要换版本就两处一起改，再 `uv sync`。
- **这是应用，不是库**：`[tool.uv] package = false`，uv 只装依赖，不把 `kbqa` 装进 `site-packages`。`kbqa/config.py` 是按源码位置推 `../data` 和 `../knowledge_base` 的，装进 site-packages 路径就错位了。
- **依赖源**：写在 `pyproject.toml` 的 `[[tool.uv.index]]`（当前指向阿里云镜像）。换源改那里，然后 `uv lock`。
- **别用 `uv pip install`**：它不读也不写 `uv.lock`，装完环境就跟锁文件漂了，`uv sync` 下次又会改回去。
- **可复现安装 / 交接检查**：`uv lock --check` 确认锁文件和 `pyproject.toml` 一致；`uv sync --frozen --no-dev` 装一个不带测试依赖、且不会顺手改锁的环境。

## 目录

| 文件 | 干什么的 |
|---|---|
| `kbqa/config.py` | 环境变量与路径；“今天”固定 2026-09-01 |
| `kbqa/cleaning.py` | 把原始 `sales` 导进 `var/clean.db` |
| `kbqa/tools.py` | 指标查询：汇总、按天、支付方式、商品排行、门店、品类、对比、单价 |
| `kbqa/loader.py` | 读知识库文件，认出 doc_id、标题、生效日期 |
| `kbqa/chunker.py` | 切块 |
| `kbqa/tokenizer.py` | 分词 |
| `kbqa/index.py` | BM25 索引 + 磁盘缓存 |
| `kbqa/retriever.py` | 检索与元数据过滤 |
| `kbqa/docfacts.py` / `units.py` | 从文档里挑句子、出引用 |
| `kbqa/planner.py` / `entities.py` / `timeparse.py` | 意图、实体、时间 |
| `kbqa/answerer.py` / `hybrid.py` / `render.py` | 组装回答 |
| `kbqa/llm.py` / `live.py` / `toolspec.py` | 模型客户端与工具回路 |
| `kbqa/service.py` / `server.py` | 编排与 HTTP 层 |
| `kbqa/feedback.py` | 反馈落盘：一条反馈一个目录，状态由 `unreviewed/` / `reviewed/` 表达 |
| `kbqa/growth.py` | 成长库命中：只读已审未过期条目，问题 + 关键槽位都一致才命中 |
| `kbqa/review_agent.py` | 审核台独立建议：重新规划 + 查数 + 检索，生成候选、差异和不确定项 |

## 接口

| 方法 | 路径 |
|---|---|
| GET | `/api/health` |
| GET | `/api/metrics/summary` |
| GET | `/api/metrics/daily` |
| POST | `/api/retrieve` |
| POST | `/api/chat` |
| POST | `/api/feedback` |
| GET | `/api/trace/{trace_id}` |
| GET | `/api/data_quality` |

## 反馈落盘

`/ui` 每条回答下有点踩入口，提交后走 `POST /api/feedback`。反馈先落盘；审核台人工定稿后写成长库，主服务下次回答会优先查成长库。

默认落在工作区的 `搬山/data/feedback/`，可用 `FEEDBACK_DIR` 覆盖：

```text
feedback/
  unreviewed/<feedback_id>/
    feedback.json   # 原问题、原回答、trace_id、用户反馈
    trace.json      # 当时的 trace 快照
  reviewed/<feedback_id>/   # 人工审核后移到这里
```

状态只看父目录，不写第三状态；后续审核系统按此约定，过期或取消审核就移回 `unreviewed/`。写入用临时目录加原子改名，避免半条记录。

## 审核台（Phase 2）

独立审核台在 `搬山/review_app/`，和主服务分开进程，读写同一批文件夹：

```bash
make run-review     # http://127.0.0.1:8011
make test-review    # 审核台测试
```

审核台会为每条反馈生成候选回答：审核台进程内直接复用只读的规划、数据工具和知识库检索，生成“建议答案 + 证据 + 差异说明 + 不确定项”，**不再调用主服务 `/api/chat`**。人工编辑后提交为已审；成长库条目同步写入 `搬山/data/growth_kb/reviewed/`。已审可以重新编辑，也可以“撤回为未审”。候选生成失败时回退原回答，并标记 `mode=fallback`，不阻断人工审核。

## 成长库接入（Phase 3）

主服务 `/api/chat` 在规划之后、调用原引擎之前先查成长库：

- 只读成长库 `reviewed/`，并在读取时按 `expires_at` 过滤；
- 问题做归一化后必须完全相同，关键槽位也必须完全相同；data/hybrid 还比指标、时间窗、对比窗和口径日；
- 命中就直接返回人工定稿，不再走原引擎；trace 里多一步 `growth_hit`，带条目 ID、原反馈 ID、命中的问题和槽位；
- 引用/数据证据沿用原反馈，避免 data 回答只剩文本、没有证据；
- `/api/health` 返回 `growth_enabled` 和 `growth_entries`。

目录默认 `搬山/data/growth_kb`，可用 `GROWTH_DIR` 覆盖；`GROWTH_KB_ENABLED=0` 可临时关掉命中。

## 数值 Supervisor（Phase 4）

主链路在规划层补了一层“数值优先”的确定性判路，不新增模型调用：

- 销量、净营业额、退款、客单价、订单数等明确指标，优先走 `data`，不再因为问法口语化掉进文档回答；
- 两个时间窗 + “比/哪个更高/哪个月”走 `compare_periods`，两边数字都给出；
- 停业、停售、故障等事件，只有同时问到金额/损失等明确指标才走 `hybrid`；只问“停业几天、什么原因”仍走 `doc`；
- 活动价、原价、促销价归到价格/混合路径，先查实际成交价，再补制度引用；
- 追问自带新月份时，先替换旧问题里的月份再继承门店，避免“那八月呢”仍答七月；
- 毛利率、成本等算不出的指标，以及导出 Excel/CSV 的请求，走拒答，不硬编数字。

## 两种模式

配了 `LLM_BASE_URL`、`LLM_API_KEY`、`LLM_MODEL` 就走模型，没配就走本地模板回答。
没有 Key 时服务照常启动，`/api/chat` 不会 500。

这三个变量走环境变量。本地想攒着可以放 `.env`（已在 `.gitignore` 里），但 `make run` 不会自动读它，需要自己导进当前 shell。

## 最近一次验证

- `make test`：131 passed；
- `make test-review`：18 passed；
- 开发集 55 题：55/55（`镇魔/phase3-dev-4.json`）；
- 主链路实测：成长库拒绝话术、数据回答都能命中；同月单店问题不命中，走原链路；
- held-out 27 条仍封存，未用于调参。

交接说明见 `HANDOVER.md`。
