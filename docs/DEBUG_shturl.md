# DEBUG_LOG（查数据链路 · 排查与修复复盘）

> 范围：仅 `GET /api/health`、`GET /api/metrics/summary`、`GET /api/metrics/daily`、`POST /api/retrieve` 四个接口与 `make rebuild`；`/api/chat` 整条规划/作答链路不在本次验收范围，仅做冒烟回归。
> 环境：Windows + PowerShell 7；Python 3.12（虚拟环境 `starter/.venv/`，`make` 内部走 `uv run`）。
> 口径基准：经营数字一律以 `knowledge_base/handbook/KB-001_指标口径手册_v3.md`（v3，现行）为准；`KB-002_指标口径手册_v2.md` 已废止，仅作历史对照，未据其取数。
> 行号基准：本记录引用的 `file:line` 均以终局工作树（commit `d111016`，工作树干净）为准，并经 `摘星/_staging/verify_refs.py` 逐条扫描断言；后续提交会导致行号位移，引用前应复跑该脚本，不得以本文行号为永久基准。
> 证据目录：排查产物留档在工作区旁的 `摧城/` 目录（只读），本文引用其下脚本与输出时按相对路径标注。

---

## 0. 背景与范围

服务是一家 5 门店连锁餐饮的「经营看板 + 问答服务」。本次排查的是「查数据」这条线：指标接口算错数字、检索接口命不中答案、接口返回与契约不符。

排查顺序：复现基线 → 对照金标独立复算定位偏差 → 修地基（清洗 / 入库 / 片段 / 缓存 / 计数）→ 修指标口径 → 补数值断言测试 → 修检索分词 → 总闸门复测与换库演练。

## 1. 怎么发现问题

### 1.1 情报线索

斥候调研报告（`斥候/斥候-查数据.md`）列出与基线代码的偏离记录。内部核对表逐条把情报结论对到源码 `file:line`，并用脚本断言（`摧城/情报/verify_refs.py`，输出 `verify_output.txt` / `verify_output.json`）。核对结论分三类：当前树仍成立、当前树已修复、斥候行号偏移。终局一次复跑共 63 条记录，63/63 PASS（成立 48、已失效 13、斥候有误 2）。

### 1.2 基线复现（不写源库，只读 `data/pos.db`）

先跑基线复现脚本，把「现状代码 + 基线清洗库」的真实数字打出来，避免照抄情报（`摧城/计量/01_baseline.py`，输出 `01_baseline_output.txt`）：

- 清洗台账：`raw_rows=18506`，`6_duplicate_row=429`，`kept_rows=17839`（销售 17802 + 退款 37）；七字段参考实现应为 `18168`（18086 + 82），真重复剔除 100。
- 索引：旧白名单入索引 32 篇；真实切块 171 段；按 `doc_id` 字典塌缩后只剩 32 段。
- 陈旧缓存：`.cache/index.json` 25 篇 / 25 段，`key=8651fac326e2…`。
- 接口侧：6 月销售-only 口径 `net_cents=15608200`、`orders(行数)=4279`、`qty=6500`；被排除的退款行 `refund_cents=-32700`、`refund_qty=14`。

### 1.3 金标对照

金标脚本从源库独立按 v3 口径重算（`摧城/计量/gold_lib.py`、`02_gold_recompute.py`，结果 `results.json`）：2026-06 全店正确值 `net_revenue=157717.00`、`refund_amount=711.00`、`orders=4286`、`aov=36.80`、`qty=6572`；`valid_sales_rows=18168`；`kb_docs=35`。M01~M06 全部与题库期望值一致，题目本身与 v3 口径无冲突。

本次复盘又用同一脚本只读复跑了一遍，清洗台账与 6 月指标逐项一致（见 §5.1）。

## 2. 怎么定位（8 条根因）

> 体例：症状 → 定位 `文件:行号` → 根因 → 修法 → 复现 / 验证方式。行号为终局当前树行号；括号内注明修复前快照位置。

### 2.1 清洗判重只用订单号，误删合法多行订单（地基-1）

- **症状**：合法多行订单（同单不同商品）被当成重复行删掉。重复剔除 429，比真重复 100 多删 329 行（销售 284、退款 45，全部属于 326 个合法多行订单）。
- **定位**：`starter/kbqa/cleaning.py:142` 已构造七字段元组 `key`；`starter/kbqa/cleaning.py:145` `if key in seen:`；`starter/kbqa/cleaning.py:148` `seen.add(key)`；`starter/kbqa/cleaning.py:149` 打出退款标记。修复前快照里判重 `if order_id in seen:` 与 `seen.add(order_id)` 只看订单号，`key` 没参与判重。
- **根因**：判重键应对七个规范化字段（订单号、日期、门店、商品、数量、金额、支付方式）全等才判重（KB-001 v3 §3.6）；旧实现只看 `order_id`，共用订单号的不同商品行被误删。
- **修法**：判重键由 `order_id` 改为七字段元组 `key`。键字段严格按 §3.6 规范化：`order_id`（strip）、日期（ISO）、`store_id`/`product_id`（去空白转大写）、`qty`、金额（分）、`payment`（strip），未凭直觉扩大或缩小键。
- **验证**：修复前 `valid_sales_rows=17839`（红，金标 18168）；修复后干净重建台账 `kept_rows=18168`（销售 18086 + 退款 82），`6_duplicate_row=100`；`02_verify_fix.py` 断言通过。

### 2.2 文档入库后缀白名单只认 `.md`（地基-2）

- **症状**：`KB-022`（.txt）、`KB-062`（.txt）、`KB-061`（.html）整体不进索引，对应检索金标永远命不中。
- **定位**：`starter/kbqa/loader.py:14` `SUPPORTED_SUFFIXES`；`starter/kbqa/loader.py:289` 后缀不在白名单即 `continue`；`starter/kbqa/loader.py:242` 无 `KB-xxx` 编号时返回 `None`，不计入文档。
- **根因**：白名单只含 `.md/.markdown`；而 `load_document()` 的 `fmt` 映射本就支持 txt/html。规则出处：`docs/API_CONTRACT.md` L13——`doc_id` 与文件格式无关。
- **修法**：白名单纳入 `.txt`、`.html`。
- **验证**：修复前入索引 32 篇；修复后入索引 35 篇；`02_verify_output.txt` 确认非 md 三篇已在 `docs_meta`；检索题 R03（KB-062）转绿。

### 2.3 索引片段被 `doc_id` 字典塌缩（地基-3）

- **症状**：一篇文档切成多段后，索引里每篇只剩最后一段；长文档前半部分检索不到。真实切块 171 段，塌缩后只剩 32 段。
- **定位**：`starter/kbqa/index.py:185` `chunks = list(chunk_documents(documents))`；`starter/kbqa/index.py:184` 注释明确「不能按 doc_id 去重（那会只留最后一段）」。修复前快照写法是 `{chunk.doc_id: chunk for ...}.values()`。
- **根因**：字典键为 `doc_id`，同文档后出现的块覆盖先出现的块。
- **修法**：索引构建不再按 `doc_id` 塌缩片段，切块结果全量保留。
- **验证**：修复前 171 段 → 索引 32 段；修复后 `rebuild_output.txt` 记录「35 篇文档，186 个片段」，`health.json` `kb_chunks=186`，片段覆盖 35 篇。

### 2.4 缓存键不含知识库内容，换库会读到旧索引（地基-4）

- **症状**：换 `DATA_DIR`/`KB_DIR` 或改动知识库文件后，服务可能命中旧索引；仓库里那份 25 篇 / 25 段的陈旧缓存即为证据。旧索引缓存还写在源码树 `.cache/`，与源码混放。
- **定位**：`starter/kbqa/index.py:23` `content_key()`；`starter/kbqa/index.py:33` 纳入 `kb_dir` 路径；`starter/kbqa/index.py:40` 纳入文件总数；`starter/kbqa/index.py:46` 逐文件 SHA-256；`starter/kbqa/index.py:205` 缓存命中比对 key + version。`starter/kbqa/config.py:52` 索引缓存落 `var_dir/index.json`。修复前快照：键只拼 `INDEX_VERSION / CHUNKER_VERSION / TOKENIZER_VERSION` 三个版本号；缓存放源码树 `.cache/`。
- **根因**：缓存键不含目录清单、文件内容或 `kb_dir` 路径，知识库变化时键不变，缓存命中旧索引。规则出处：`docs/API_CONTRACT.md` §5——索引必须能感知知识库变化，不依赖本机绝对路径。
- **修法**：① `content_key()` 在版本号之外纳入 `kb_dir` 路径、文件总数、每个文件的相对路径与字节 SHA-256；文件增删、内容改动、换目录，键都会变。② 索引缓存作为运行期产物改放 `var_dir` 下，与 `clean.db` 同目录，不再落在源码树。
- **验证**：同目录两次重建键一致（终局 `a5bb8f556391`）；换库演练键变为 `b3537a1843bd`（见 §5.7）；新缓存落 `starter/var/index.json`，源码树不再生成 `.cache/`。

### 2.5 `health` 的 `kb_docs` 数目录文件而非入索引文档（地基-5）

- **症状**：`kb_docs=36`，把无编号 `README.md` 也算进去；契约要求是实际进入索引的文档数。
- **定位**：`starter/kbqa/service.py:70` `"kb_docs": len(self.index.docs_meta)`；`starter/kbqa/service.py:71` `kb_chunks = len(self.index.chunks)`；`starter/kbqa/service.py:72` `valid_sales_rows` 转调 `tools.valid_sales_rows()`。修复前快照：`kb_docs` 用 `kb_dir.rglob("*")` 数目录文件。
- **根因**：旧实现数目录全部文件；`index.docs_meta` 的键集才是成功入库的文档集合。规则出处：`docs/API_CONTRACT.md` §1。
- **修法**：`kb_docs` 改取 `len(self.index.docs_meta)`。
- **验证**：修复前 `kb_docs=36`（红，金标 35）；修复后 `health.json` `kb_docs=35`，health 题 N01 转绿。

### 2.6 `summary` 指标口径整套反转（指标-A）

- **症状**：基线库 + 旧代码口径下，M01（2026-06 全店）实测 `net_revenue=156082.00`、`refund_amount=0.00`、`orders=4279`、`aov=36.48`、`qty=6500`；金标应为 `157717.00`、`711.00`、`4286`、`36.80`、`6572`。
- **定位**：`starter/kbqa/tools.py:87` `query_metrics`；`starter/kbqa/tools.py:99` 净额全量 `SUM(amount_cents)`；`starter/kbqa/tools.py:100` 退款额 `SUM(CASE WHEN is_refund = 1 THEN -amount_cents ELSE 0 END)`；`starter/kbqa/tools.py:101` 订单数 `COUNT(DISTINCT CASE WHEN is_refund = 0 THEN order_id END)`；`starter/kbqa/tools.py:102` 销量 `CASE WHEN is_refund = 0 THEN qty ELSE -qty`；`starter/kbqa/tools.py:109` 客单价 `Decimal(net_cents) / 100 / orders`；`starter/kbqa/tools.py:116` 返回体 `"refund_amount": yuan(refund_cents)`；舍入 `ROUND_HALF_UP` 在 `starter/kbqa/tools.py:24`。
- **根因**（修复前五处，差异分解 D02–D06）：
  - D02：summary SQL 带 `AND is_refund = 0`，退款行整行排除；v3 要求净额 = 销售行金额 + 退款行金额（退款为负，相减）。
  - D03：退款列写死字面量 `0`，`refund_amount` 恒 0；v3 要求退款金额 = 退款行金额之和的绝对值。
  - D04：orders 用 `COUNT(*)` 明细行数；v3 要求有效订单数 = 销售行不同 `order_id` 个数。
  - D05：销量只 `SUM(qty)` 销售行，未减退款 qty；v3 要求销量 = 销售 qty 和 − 退款 qty 和。
  - D06：客单价分子随 D02、分母随 D04 同时失真（`ROUND_HALF_UP` 本身正确）；v3 要求客单价 = 净额 ÷ 有效订单数，四舍五入 2 位。
- **修法**：SQL 与返回字段对齐 v3 §4；派生方法 `payment_mix` / `by_store` / `by_store_category` / `compare_periods` 复用 `query_metrics`，口径随动。已实测无除零、无负客单价，空区间 `aov=null`，份额计算有零值守卫。
- **验证**：闸门一（地基已修、口径未修）2026-06 全店 `158428.00 / 0.00 / 4343 / 36.48 / 6601`；闸门二起 `157717.00 / 711.00 / 4286 / 36.80 / 6572`，metrics 6/6 全绿。

### 2.7 `daily` 与 `summary` 两套净额（指标-B）

- **症状**：旧口径下 2026-06 全月，summary 区间净额 `156082.00`，按天净额求和 `155755.00`，差额 **−327.00**；daily 订单分母与 summary 也不一致。
- **定位**：`starter/kbqa/tools.py:122` `daily_metrics`；`starter/kbqa/tools.py:128` 日净额全量 `SUM(amount_cents)`；`starter/kbqa/tools.py:129` 日订单 `COUNT(DISTINCT CASE WHEN is_refund=0 THEN order_id END)`；`starter/kbqa/tools.py:141` 缺失日期补齐 `(0, 0)`；`starter/kbqa/tools.py:147` 当日无订单时 `aov=None`。
- **根因**：旧 summary 的 SQL 排除退款，而 daily 按天金额 `SUM(amount_cents)` 未过滤退款，两条链路口径不一致；订单分母两边也对不上。
- **修法**：daily 与 summary 同一套口径（净额全量、订单 distinct 销售）；缺日补齐，当日无订单 `aov=null`。
- **验证**：总闸门 `contract_checks.txt` L1：`daily_days=30 daily_net_sum=157717 summary_net=157717 一致=True`；30 天逐日净额求和 = summary 区间净额，旧差额 −327.00 的现象消除。

### 2.8 检索分词粒度过大，中文整句成一个超长 token（检索）

- **症状**：15 道检索题中 6 道红（R01、R04、R05、R11、R13、R15），金标文档未进 top-5，gold 词项得分全 0.0。探针同时确认文档已入库、正文解析正常，排除「文档没进索引」。
- **定位**：`starter/kbqa/tokenizer.py:9` `TOKENIZER_VERSION = "tokenizer-3"`；`starter/kbqa/tokenizer.py:16` `_WORD_RE`；`starter/kbqa/tokenizer.py:38` 中文长串二元组切片 `run[i : i + 2]`。修复前快照：`tokenizer.py` 旧 L22 `return normalise(text).split()`，只按空白切分。
- **根因**：中文句子内部没有空格，整句成为一个超长 token；索引侧同样按空白切，整句 token 与任何片段都不相等，BM25 词项得分趋近 0.0，结果靠别名 / 文档先验垫底补位。离线脚本装配 `BM25Index` + `Retriever` 逐题打印分词、得分与 gold 位次，四类假设逐一排查：① 分词粒度——**成立，主根因**；② 标题 / 文件名未参与打分——不成立；③ 片段粒度太大稀释得分——不成立；④ 每篇只取一段把同篇其它片段挤掉——不成立。后三项不改。
- **修法**：分词由「按空白切整句」改为「英文 / 数字整词 + 中文相邻二元组（bigram）」；`TOKENIZER_VERSION` 由 `tokenizer-2` 升到 `tokenizer-3`，旧索引缓存自动失效重建。`retriever.py` / `chunker.py` / `index.py` 为空 diff，未改。
- **验证**：修复前检索 9/15；从零 `python -m kbqa.rebuild` 重建索引后复测 15/15。位次：R01 #15→#2、R04 #6→#5、R05 #23→#1、R11 #23→#1、R13 #10→#1、R15 #16→#1；其余 9 题本来就绿，改后保持。

## 3. 怎么修（4 个提交）

提交链按「地基 / 指标 / 测试 / 检索」分组（据 `.git/logs/HEAD` 只读核对，本次未做任何 git 写操作）：

| commit | 主题 | 改动 |
|---|---|---|
| `b9485e5` | 地基：去重 / 入库与片段 / 缓存与计数 | `cleaning.py` 判重键改七字段元组；`loader.py` 白名单纳入 `.txt/.html`；`index.py` 缓存键纳入 `kb_dir` + 清单 + 逐文件 SHA-256，片段列表不再按 `doc_id` 塌缩；`config.py` 索引缓存改落 `var_dir/`；`service.py` `kb_docs` 取 `len(docs_meta)`；清出被 git 跟踪的旧 `.cache/index.json` |
| `a7e3ab0` | 指标口径对齐 KB-001 v3 §4 | `tools.py`：净额全量求和；退款额取负求和；订单数 distinct 销售 `order_id`；销量销售 qty 减退款 qty；返回体退款额去掉二次取反；daily 与 summary 同口径 |
| `240f587` | 口径数值断言与接口不变量测试 | `tests/caliber_reference.py`（独立参考实现，不复用 `kbqa.tools` 路径）、`conftest.py`、`test_metrics_caliber.py`、`test_health_invariants.py`、`test_param_validation.py`、`test_retrieve_shape.py` |
| `d111016` | 检索分词改中文二元组 | `tokenizer.py`：英文 / 数字整词 + 中文相邻 bigram；`TOKENIZER_VERSION` `tokenizer-2 → tokenizer-3`，旧索引缓存自动失效；`retriever.py` / `chunker.py` / `index.py` 空 diff |

## 4. 数字差异分解表

> 对照区间 2026-06-01 ~ 06-30，全店。场景定义：S0 现状（错误去重 + 错误口径）、S1 只修去重、S2 只修退款口径、S3 双修复（正确值，即终局实测值）。底稿：`摧城/计量/差异分解.md`、`results.json`。

### 4.1 四场景指标对照

| 指标 | S0 现状 | S1 只修去重 | S2 只修退款口径 | S3 正确值（终局实测） | S0−S3 | S1−S3 | S2−S3 |
|---|---:|---:|---:|---:|---:|---:|---:|
| net_revenue（元） | 156082.00 | 158428.00 | 155755.00 | **157717.00** | −1635.00 | +711.00 | −1962.00 |
| refund_amount（元） | 0.00 | 0.00 | 327.00 | **711.00** | −711.00 | −711.00 | −384.00 |
| orders（单） | 4279 | 4343 | 4279 | **4286** | −7 | +57 | −7 |
| aov（元） | 36.48 | 36.48 | 36.40 | **36.80** | −0.32 | −0.32 | −0.40 |
| qty（件） | 6500 | 6601 | 6486 | **6572** | −72 | +29 | −86 |

读法：

- **净额**：S1 比正确值高 711.00（退款未抵减）；S2 比正确值低 1962.00（去重丢行未补回）；S0 被两股反向误差拉到 −1635.00。
- **退款金额**：现状与 S1 恒为 0；S2 只统计到基线库里幸存的 7 条 6 月退款（327.00），另有 384.00 退款行被错误去重丢掉，未进 S2。
- **订单数**：S0/S2 为 4279；S1 按明细行数计为 4343（多行订单被重复计数，+57）；正确值 4286。
- **销量**：S1 未减退款量 +29；S2 减了基线库幸存退款 14 件，仍比正确值少 86 件（丢行影响）；S0 未减退款且丢行，净 −72。

### 4.2 净额桥（两条修复路径，元）

**路径 A：先修去重，再修退款口径**

| 步骤 | 净额 | 变动 | 说明 |
|---|---:|---:|---|
| S0 现状 | 156082.00 | — | 错误清洗 + 错误口径 |
| S1 只修去重 | 158428.00 | **+2346.00** | 补回被误删多行订单的销售金额 |
| S3 双修复 | 157717.00 | **−711.00** | 抵减 6 月全部退款 711.00 |

**路径 B：先修退款口径，再修去重**

| 步骤 | 净额 | 变动 | 说明 |
|---|---:|---:|---|
| S0 现状 | 156082.00 | — | 错误清洗 + 错误口径 |
| S2 只修退款口径 | 155755.00 | **−327.00** | 抵减基线库幸存的 6 月退款 327.00 |
| S3 双修复 | 157717.00 | **+1962.00** | 补回被误删行：销售 +2346.00，同时补回被误删退款 384.00，净 +1962.00 |

闭合校验：2346.00 − 384.00 = 1962.00；711.00 = 327.00 + 384.00。两条路径总修正都是 +1635.00：路径 A `+2346.00 − 711.00 = +1635.00`；路径 B `−327.00 + 1962.00 = +1635.00`，即 `157717.00 = 156082.00 + 1635.00`。

### 4.3 行级分解

| 阶段 | 行数 | 销售行 | 退款行 | 说明 |
|---|---:|---:|---:|---|
| 原始 `sales` | 18506 | — | — | 源库原始明细 |
| 基线清洗后（现状，错误去重） | **17839** | 17802 | 37 | 按 `order_id` 单字段去重 |
| 金标清洗后（正确去重） | **18168** | 18086 | 82 | 七字段完全一致才判重 |
| 错误去重多删 | **329** | 284 | 45 | 全部属于 326 个合法多行订单 |

两侧剔除台账对照：

| 剔除原因 | 基线（现状） | 金标（正确） |
|---|---:|---:|
| 日期不可解析 | 8 | 8 |
| 金额为空 / 不可解析 | 150 | 150 |
| qty ≤ 0 | 30 | 30 |
| 门店外键缺失 | 10 | 10 |
| 商品外键缺失 | 40 | 40 |
| 重复行 | **429** | **100** |
| 保留 | 17839 | 18168 |

前 5 步两侧完全一致（18268 行通过）；差异只出在第 6 步去重。典型样本：`ORD118029`（S04，2026-08-31，P10 + P15 两行）、`ORD102991`（S01，2026-05-21，P01 + P14 两行），属合法一张单多商品，必须全部保留。

### 4.4 为什么「只修退款口径」会更远离真相（遮挡效应）

现状净额 156082.00 是两股反向误差叠加后的结果：

- **去重丢行（压低收入）**：6 月净影响 −1962.00（误删销售 2346.00，同时误删退款 384.00，净额 −1962.00）。
- **退款未抵减（抬高收入）**：基线库幸存的 6 月退款 327.00 没有从净额里扣掉，把收入抬高 327.00。

两者相抵：`−1962.00 + 327.00 = −1635.00`，即现状比正确值低 1635.00。若只修退款口径、不去重（S2），相当于撤掉了 +327.00 这个抵消项，却仍背着 −1962.00 的丢行损失：净额 155755.00，相对正确值 **−1962.00**，比现状（−1635.00）还要低 327.00——方向上看似「修了退款」，数字却离真相更远。去重与退款口径必须一起修，单独修任一项都会让误差朝另一个方向暴露。

## 5. 怎么验证

### 5.1 进程内自检（不写 `var/`、`.cache/`）

`摧城/计量/02_verify_fix.py` 输出（`02_verify_output.txt`）：

```
清洗台账: {... "kept_rows": 18168, "kept_sales_rows": 18086, "kept_refund_rows": 82}
入索引文档数: 35
索引片段数: 186
片段覆盖文档数: 35
非 md 文档已入索引: KB-022, KB-061, KB-062 OK
自检通过
```

本次复盘复跑同一脚本（`VAR_DIR` 指向临时目录，未覆盖 `starter/var`）：台账 18168（18086 + 82）、35 篇、186 段、覆盖 35 篇，缓存键前 12 位 `a5bb8f556391`，两次计算一致，非 md 三篇在索引内。

### 5.2 干净重建（总闸门）

先删 `starter/var` 与 `starter/.cache`，再在 `starter/` 目录 `make rebuild`（`starter/Makefile:17`，等价 `python -m kbqa.rebuild`）。重建输出（`摧城/闸门/总闸门/rebuild_output.txt`），退出码 0：

```
清洗完成：{"raw_rows": 18506, "removed": {"1_unparseable_date": 8, "2_empty_amount": 150,
  "3_qty_le_zero": 30, "4_store_not_in_stores": 10, "5_product_not_in_products": 40,
  "6_duplicate_row": 100}, "kept_rows": 18168, "kept_sales_rows": 18086, "kept_refund_rows": 82}
索引完成：35 篇文档，186 个片段，缓存键 a5bb8f556391
告警：跳过没有 KB 编号的文件：README.md
```

### 5.3 三轮评测演进

起服务后跑评测（同一题库、同一容差判据）：

| 阶段 | 总分 | metrics | retrieval | health | 证据 |
|---|---:|---:|---:|---:|---|
| 闸门一（地基已修，口径 / 分词未修） | 14.00 / 22.00（63.6%） | 4 / 6 | 9 / 15 | 1 / 1 | `摧城/闸门/闸门一/report.md` |
| 闸门二（口径已修，分词未修） | 16.00 / 22.00（72.7%） | 6 / 6 | 9 / 15 | 1 / 1 | `摧城/闸门/闸门二/report.md` |
| 总闸门（分词已修，终局） | **22.00 / 22.00（100.0%）** | **6 / 6** | **15 / 15** | **1 / 1** | `摧城/闸门/总闸门/report.md` |

终局健康快照（`health.json`）：`kb_docs=35`、`kb_chunks=186`、`valid_sales_rows=18168`、`today=2026-09-01`、`data_period=2026-05-01~2026-08-31`、`index_key=a5bb8f556391`；告警仅「跳过没有 KB 编号的文件：README.md」。

### 5.4 指标红绿对照（2026-06 全店）

| 字段 | 闸门一（口径未修，红） | 总闸门（口径修复后，绿） | 金标 |
|---|---:|---:|---:|
| net_revenue | 158428.00 | **157717.00** | 157717.00 |
| refund_amount | 0.00 | **711.00** | 711.00 |
| orders | 4343 | **4286** | 4286 |
| aov | 36.48 | **36.80** | 36.80 |
| qty | 6601 | **6572** | 6572 |

- daily 与 summary 闭合：`daily_days=30 daily_net_sum=157717 summary_net=157717 一致=True`。
- 空区间：全 0、`aov=null`；S03 2026-06-12：net 842.00 / orders 27 / aov 31.19。

### 5.5 检索复测

- 改前 9/15，6 道红题 gold 词项得分全 0.0；改后从零重建索引复测 **15/15**。
- 位次对照（`摧城/检索-记录.md` §2.3）：R01 #15→#2；R04 #6→#5；R05 #23→#1；R11 #23→#1；R13 #10→#1；R15 #16→#1；其余 9 题本来就绿。
- top_k 各档（`contract_checks.txt` L2-6）：1/3/5/20/1000 → 1/3/5/20/167 条，全部 score 降序。1000 封顶 167 的原因：186 段中 19 段属已废止版本（KB-002、KB-010、KB-012）被时效过滤，可检索池 167。

### 5.6 脏参数与 chat 冒烟

- 脏 query：空 / `null` / 缺字段 / 数字 → 200 返 5 条；`top_k=0`、`-1` → 422；`top_k=99999` → 200 返 167；均无 500。
- summary 脏参数：`2026-06-31` → 400；`start>end` → 200 全 0、`aov=null`；缺 `start` → 400。
- `POST /api/chat` → 200，答案「2026 年 6 月（全部门店）：净营业额 157717.00 元，有效订单数 4286 单，客单价 36.80 元，销量 6572 件，退款金额 711.00 元。」数字随口径修正确了（属应有变化），响应结构未变。

### 5.7 换库演练（验收第 5 条）

拷 `data/` 与 `knowledge_base/` 到隔离副本，`mutate.py` 把 2026-06-01 共 9 笔金额各 +1.00 元、删除 KB-029；以 `DATA_DIR / KB_DIR / VAR_DIR` 指向副本重建（`摧城/闸门/总闸门/drill_check.txt`）：

```
换库后 health: kb_docs=34 kb_chunks=177 valid_sales_rows=18168 index_key=b3537a1843bd
换库后 summary 2026-06: net=157726 refund=711 orders=4286 aov=36.8 qty=6572
预期 net = 157717 + 9.00 = 157726.00 -> 实际 157726 匹配=True
```

证明：没有写死数字、不依赖本机绝对路径、索引能感知知识库变化。

### 5.8 回归测试

`make test`（等价 `python -m pytest tests -q`）结果（`摧城/闸门/闸门二/make_test_output.txt`）：**32 passed**（既有 17 + 新增 15），1 条 Starlette/httpx 弃用告警，退出码 0。

## 6. 人机协作记录（AI 用法）

### 6.1 AI 真正起作用的环节

- **复现与定位**：写基线复现脚本、四场景分解脚本、离线检索探针；把斥候测绘结论逐条对到 `file:line` 并用脚本断言，避免照抄情报行号。
- **写测试**：按 v3 口径写独立参考实现（不复用 `kbqa.tools` 代码路径），再拿接口返回与参考实现对账，补充数值断言与接口不变量测试；断言里不写死金标常量。
- **跑闸门**：三轮评测、脏参数矩阵、换库演练、top_k 档位稳定性复测，都由脚本批量执行并落盘原始输出。

### 6.2 AI 出过错、被人 / 测试纠正的具体案例

**案例 1：参考实现把「空串环境变量」当成有效路径，`make test` 下打不开数据库。**

- 环节：写口径断言测试时，AI 生成的 `tests/caliber_reference.py` 参考实现用 `os.environ.get("DATA_DIR", fallback)` 读库路径。
- 出错点：Makefile `export DATA_DIR KB_DIR VAR_DIR ...`，未赋值时子进程拿到的是**空串**；参考实现把空串当有效路径，解析到错误目录，`make test` 下报 `OperationalError: unable to open database file`。而直连 venv / `uv run` 手动跑又全绿——测试在闸门命令下失败、手动复现却是绿的，容易被误判成环境抖动。
- 怎么发现：`make test` 闸门实跑暴露失败；对照生产代码 `config.py` 的 `_path_from_env` 本就有 `if raw else fallback` 守卫，才定位到参考实现缺同样的空串判断。
- 纠正：参考实现增加 `_env_path()`，空串视同未设置、回退默认路径；生产代码未受影响。记录见 `摧城/阶段二-口径与测试-记录.md` §7。

**案例 2：检索开局提了三个错误假设，被离线探针证据逐一推翻。**

- 环节：定位 6 道红题金标未进 top-5 时，AI 先入为主列了三个候选：② 标题 / 文件名没参与打分；③ 片段粒度太大稀释得分；④ 每篇只取一段把同篇其它片段挤掉。
- 怎么发现：离线脚本装配 `BM25Index` + `Retriever`，逐题打印 query 分词、候选片段得分、gold 位次与输给的对手。证据表明：标题词已随片段前缀入 postings；R05/R11/R15 在分词修复后 gold 直接到 #1，未见被长段稀释；`MAX_CHUNKS_PER_DOC=1`（`starter/kbqa/retriever.py:32`）只在挑选返回片段时起作用。三个假设逐一不成立。
- 纠正：不改 `retriever.py` 权重、不改 `chunker.py` 片段粒度、不改每篇取一段机制；主根因锁定分词粒度。避免了去动三处本来没问题的代码。记录见 `摧城/检索-记录.md` §2.2。

**案例 3：斥候测绘的两处 Makefile 行号偏移，被行号扫描脚本纠正。**

- 环节：核对情报与源码时，斥候报告把 `rebuild` 目标标在 L14-15、`clean` 目标标在 L23-24。
- 怎么发现：`verify_refs.py` 扫描当前树，命中 `starter/Makefile:17`（`-m kbqa.rebuild`）与 `starter/Makefile:26`（`rmtree('var', ...)`），实际偏移 2 行。命令内容与方向结论成立，行号以源码扫描为准。
- 纠正：核对表判为「斥候有误」2 条，引用行号全部以当前树重扫结果为准，不抄斥候旧行号。

### 6.3 边界与克制

- 口径判定以 KB-001 v3 手册与金标独立复算为准，不采信对口径的直觉推断；未跑过的结论不写成既成事实。
- 检索补丁里没有出现任何 KB 编号、商品名、门店名、题目关键词或答案数字；唯一外部资源是 KB-003 别名词典，走既有通用解析通道。

## 7. 遗留与观察项

1. **运行期热替换（D12）**：服务为单例，`starter/kbqa/service.py:40` 缺件才建清洗库，`starter/kbqa/service.py:43` 索引以 `rebuild=not only_if_missing` 装载，无路由触发重建。换库演练已证明环境变量指向副本可独立重建；线上热替换入口是否补，另行评估。
2. **工具 schema 缺参（D15）**：`unit_price_check` 工具 schema 缺 `store_id` 入参；该工具不在本次四接口评测范围，后续顺带核对。
3. **估算文档不得当答案**：周报、纪要、复盘的人工估算数字只作背景；检索侧对 `estimates_only` 文档降权（`starter/kbqa/retriever.py:150` 判断，`starter/kbqa/retriever.py:29` `ESTIMATE_DOC_PENALTY`），回答不得引用其估算值作为经营数字。
4. **超大 top_k 封顶**：可检索池 167；若评审题库出现超大 `top_k`，需确认判定口径与此一致。
5. **R04 边际最薄**：跨语言邮件题答案段不含中文查询词，当前 #5 依赖别名概念分 + 文档先验（`starter/kbqa/retriever.py:25` `DOC_PRIOR`、`starter/kbqa/retriever.py:176` 别名词项 0.6 权重），安全边际为 6 题中最薄。换库后同类场景若别名登记不全，应补知识库别名词典（KB-003），不是改检索代码。
6. **bigram 折中**：无第三方分词库下靠 IDF 与长度归一压噪；未调 BM25 `K1/B`（`starter/kbqa/index.py:19`、`starter/kbqa/index.py:20`），未改片段上限与重叠；新库术语更长时先离线打分定位再评估是否补 unigram 或接入分词库。
7. **口径红线**：KB-002 v2 已废止，任何数字不得按其旧算法（退款剔除、空金额回填、明细行数分母、销量不减退款）取数。
8. **KB-002 正本安全**：库内正本完好，git 自初始提交 `3af4d5c` 从未修改，可随时从 git 恢复；不要再改动 `knowledge_base/`。开工时桌面上曾存在一份 v2 备份副本，后已不在原位；该副本去向不影响库内正本，落档不再记录其本机路径。

## 8. 复跑命令速查

```powershell
# 解释器：starter/.venv/Scripts/python.exe；make 内部走 uv run

# 基线复现（只读源库；脚本在摧城/计量/ 下）
python 摧城/计量/01_baseline.py

# 修复后进程内自检（不写 var/.cache）
python 摧城/计量/02_verify_fix.py

# 行号复核（只读源码，输出到 摧城/情报/）
python 摧城/情报/verify_refs.py

# 干净重建清洗表 + 检索索引（在 starter/ 目录）
cd starter
make rebuild

# 起服务（调试）
python -m uvicorn kbqa.server:app --host 127.0.0.1 --port 8000

# 评测（另一终端，服务起来后）
python eval/run_eval.py --base-url http://127.0.0.1:8000 `
  --questions eval/public_questions.jsonl --out <报告目录>

# 回归测试
python -m pytest tests -q
```

> 注意：任何重建都应把 `VAR_DIR` 指向独立临时目录，不要覆盖 `starter/var`；本次复盘复跑即按此隔离执行。

## 9. 勘误（草稿 → 终局实测）

> 底稿为 `摧城/DEBUG_LOG-查数据-草稿.md`。下表列出落档时相对草稿做过的校正；基线场景数字（S0 / S1 / S2）与终局数字（S3）分属不同场景，草稿已注明，本文在 §4 按场景拆开，避免混用。

| # | 项 | 草稿写法 | 终局实测 / 落档处理 | 依据 |
|---|---|---|---|---|
| 1 | 行号校验时间 | 2026-12-08 11:52:12 +08:00，63/63 PASS | 校验时间以 `摧城/情报/verify_output.json` 的 `verified_at` 为准：2026-12-08 11:56:13；63 条记录 63/63 PASS（成立 48 / 已失效 13 / 斥候有误 2），判定分布不变 | `verify_output.txt` / `verify_output.json` |
| 2 | 本机绝对路径 | §0 环境行与 §6 速查命令写了 venv 解释器、`make.exe`、摧城目录的本机绝对路径 | 全部改为仓库 / 工作区相对路径，文档中不出现任何本机绝对路径；符合 `docs/API_CONTRACT.md` §5「不依赖本机绝对路径」 | 落档要求 + 契约 §5 |
| 3 | KB-002 备份事件 | 记录了桌面备份的本机路径、字节数与哈希 | 删除本机路径细节，仅保留「库内正本完好、初始提交 `3af4d5c` 从未修改、可从 git 恢复」的结论 | 落档要求；`摧城-战报.md` 第四节第 6 条 |
| 4 | 基线 vs 终局数字易混 | 草稿 §1.2、§4.4 同页出现 156082.00 / 158428.00 / 157717.00 三组净额 | 按场景拆开标注：156082.00 / 4279 / 6500 为 S0（错误清洗 + 错误口径）；158428.00 / 4343 / 6601 为 S1（只修去重）；157717.00 / 4286 / 6572 为终局 S3 | `摧城/计量/results.json` 四场景对照 |
| 5 | 早期自检缓存键 | 早期进程内自检输出键前缀 `396ea618f8db`（副本环境产物） | 终局干净重建与本次复跑键前缀均为 `a5bb8f556391`；文档以 `rebuild_output.txt` / `health.json` 为准，不沿用早期副本键前缀 | `02_verify_output.txt` L5；`rebuild_output.txt` L5；本次复跑输出 |
