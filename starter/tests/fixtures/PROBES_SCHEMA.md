# 检索探针集规范 v1

本文件冻结探针集的字段与判据。A 工作流（分词器）产出 `retrieval_probes.jsonl`，B 工作流（多片段）在其上补片段级金标，产出 `probes_with_span.jsonl`。**两个工作流共用本规范，不得各自另立字段。**

## 文件

- `摘星/探针/retrieval_probes.jsonl`：UTF-8 无 BOM，每行一个 JSON 对象。
- `摘星/探针/probes_with_span.jsonl`：B 工作流产出，在 v1 字段基础上**只增不改**（见文末）。

## 字段

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `qid` | str | 是 | `P001`…`P060`，全局唯一，永不重排 |
| `query` | str | 是 | 用户真实会怎么说这句话；**不得出现 doc_id、文件名、文件路径** |
| `gold_doc_ids` | list[str] | 是 | 能正确回答该问题的文档 doc_id；拒答题为 `[]` |
| `doc_type` | str | 是 | `handbook` / `policies` / `notices` / `reports` / `stores` / `reference` / `legacy`，取源文件所在目录名 |
| `kind` | str | 是 | `normal` / `mix_lang` / `long` / `refuse` |
| `evid_quote` | str | 是 | 从源文档**逐字复制**的证据片段，≤80 字；跨行时用单个空格连接 |
| `source_path` | str | 是 | 相对 `knowledge_base/` 的路径，如 `policies/KB-013_退款政策_v2.md` |
| `note` | str | 否 | 为什么这条探针值得存在（陷阱、易混文档等） |

## 硬性要求

1. **规模**：40~60 条，且 35 篇文档每篇至少被 1 条探针覆盖（覆盖表必须随手产出，落在 `摘星/探针/coverage.md`）。
2. **复杂格式必覆盖**：`notices/KB-022_Supplier_Email_Salmon_Incid…txt`（英文邮件）、`legacy/KB-062_旧OA导出_营业时间调整通知.txt`（GBK 导出）、`reference/KB-061_常见问题FAQ.html`（HTML）。
3. **口径区分必覆盖**：至少 4 条问"制度条款"的探针，金标只能是 `handbook`/`policies`；至少 2 条问"某店某周的数字/事件"的探针，金标只能是 `reports`。用于证明检索不会把周报当成制度、也不会把制度当成周报。
4. **版本混淆**：v1/v2/v3 并存的政策（KB-010/011、KB-012/013、KB-001/002）各至少 1 条，问"现行"的探针金标指向新版，问"以前/旧口径"的指向旧版。
5. **`kind` 配额**：
   - `mix_lang` ≥ 5：中英混写，如"salmon 那批货赔了多少"。
   - `long` ≥ 5：单句 ≥ 30 字，带从句或口语铺垫。
   - `refuse` ≥ 4：知识库答不了的（员工工资、当天天气、竞品营收等），`gold_doc_ids` 为 `[]`。
   - 其余为 `normal`。

## 金标合法性（脚本必须校验，输出落 `摘星/闸门/A/probe_lint.txt`）

1. `evid_quote` 规范化后（NFKC、去空白、小写）必须是 `source_path` 指定文档规范化文本的**子串**。
2. `gold_doc_ids` 每一项必须真实存在于索引 `docs_meta`，且**至少一个**包含该 `evid_quote`（拒答题除外）。
3. `query` 不得包含 `KB-` 前缀字符串或 `.md/.txt/.html` 后缀。
4. `qid` 唯一，`kind`/`doc_type` 取值合法。

不满足任一条的探针不得进入评测——宁可少一条，不留一条主观编造的金标。

## probes_with_span.jsonl 追加字段（B 工作流）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `gold_chunk_ids` | list[str] | 承载 `evid_quote` 的 chunk_id（按 chunker 实际切分结果，允许 0 个 = 该探针不参与片段级评测） |
| `evid_para_index` | int | `evid_quote` 落在源文档的第几个段落/小节（从 1 起，按 chunker 的段落切分口径） |
| `span_note` | str | 说明答案句在片段内偏前/偏后的情况 |
