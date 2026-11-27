# E12 本地工作台（Local Workbench）

## 1. 目标与边界

E12 把 E0–E11 已产生的证据账本、验收报告、回归报告收敛为**本地可编程工作台**：统一索引、只读查询、报告导航、可复现导出。

E12 **不新增**：hook、trace sink、native code、网络传输、UI、样本/SO/APK/报告正文/内存 dump 字节导出。它只消费本机 `artifacts/` 下已有报告，不把“可验证”偷换成“可分析”，也不把 `unknown` 升级成完整证据链。

## 2. 文件

- `tools/e12_local_workbench.py`
  - `WORKBENCH_VERSION = "e12-workbench-1.0"`
  - `INDEX_SCHEMA_VERSION = "e12-index-schema-1.0"`
  - `EXPORT_VERSION = "e12-export-1.0"`
  - `build_index(artifacts_dir)`：扫描 `artifacts/*.json`。
  - `query(index, stage/kind/passed/event_type/name_contains)`：只读过滤。
  - `navigate(index, stage/kind/since/name_contains/limit)`：按本地 mtime 定位报告。
  - `export_report(report, artifacts_dir, workspace_root)`：只导出元数据。
- `tools/check_e12_local_workbench.py`：本地验收，输出 `artifacts/e12-local-workbench-acceptance.json`。
- 本文件：范围、schema、边界、复现命令、实测结果。

## 3. 索引 schema

每条索引项：

- `name` / `path` / `stage` / `kind` / `size` / `mtime`
- `passed` / `checks_count` / `event_types`
- `pid` / `serial` / `plan_hash` / `offset_spec`
- `error`：仅损坏或非对象报告时填写（`invalid_json` / `non_object_report`），不抛异常终止整个索引。

`stage` 由文件名判定：`P18/P1-core/P2/E0/E1…E11/P17/other`。
`kind` 由文件名判定：`acceptance / ledger / summary / probe / regression / report`。

## 4. 查询 / 导航 / 导出

- 查询：`stage`、`kind`、`passed`、`event_type`、`name_contains` 全部为 AND 过滤。
- 导航：按本地文件 mtime 倒序定位，支持 `since` 与 `limit`；只给路径/阶段/状态，不读报告正文进导出。
- 导出：仅含报告文件名、sha256、size、stage/kind/passed/checks_count、`git_heads`、`local_hashes`、`offset_spec`、版本字段与 `no_sample_bytes=true`；**不含**检查明细、证据正文、样本字节、SO/APK、内存 dump 内容。

## 5. 复现命令

```powershell
# 本地验收（不需要设备）
& 'D:\work\test\frida-c\build-verify-client\Scripts\python.exe' tools\check_e12_local_workbench.py --output artifacts\e12-local-workbench-acceptance.json

# CLI
& 'D:\work\test\frida-c\build-verify-client\Scripts\python.exe' tools\e12_local_workbench.py index --output artifacts\e12-index.json
& 'D:\work\test\frida-c\build-verify-client\Scripts\python.exe' tools\e12_local_workbench.py query --stage E11 --kind acceptance --output artifacts\e12-query-e11.json
& 'D:\work\test\frida-c\build-verify-client\Scripts\python.exe' tools\e12_local_workbench.py navigate --stage E11 --kind acceptance --output artifacts\e12-nav-e11.json
& 'D:\work\test\frida-c\build-verify-client\Scripts\python.exe' tools\e12_local_workbench.py export --report e11-batch-analysis-acceptance.json --output artifacts\e12-export-e11.json
```

## 6. 证据边界

- E12 不生成新的运行时事实；索引里的 `passed/checks_count/event_types` 来自已有报告。
- `export_report` 只导出元数据；`body_included=false`、`no_sample_bytes=true`。
- 损坏 JSON 与非对象 JSON 被显式标记，不伪装成通过；导出会拒绝它们。
- UI 仍默认永久后置；默认交互面是 CLI + JSON + Markdown。

## 7. 实测结果

- `artifacts/e12-local-workbench-acceptance.json`：`passed=true`，47/47；`workbench_version=e12-workbench-1.0`，`index_schema_version=e12-index-schema-1.0`，`export_version=e12-export-1.0`。
- 索引实测：`report_count=473`，`passed_count=422`，`error_count=12`（损坏/非对象/旧临时报告被显式标记，不崩溃）。
- 查询实测：E11 stage 12 项、acceptance kind 17 项；可按 `passed`、`event_type`、`name_contains` 过滤。
- 导航实测：定位 `e11-batch-analysis-acceptance.json`，limit 生效。
- 导出实测：`artifacts/e12-export-e11.json` 只含元数据；`report_sha256=5fee74efb52d90971db3220df51dfe6ed10b6e8139864bb8007c4614aa74ec2a`；`no_sample_bytes=true`、`body_included=false`；不含 checks/evidence 正文。
- 全量回归：`artifacts/e12-reg-summary.json` 输出 `TOTAL 512 ALLPASS True`。P18 四变体、P1-core 17、E1 16、E2 24、E3 24、E4 18、E5 32、E6 27、E7 29、E8 19、E9 35、E10 29、E11 37、P17 九组全绿。
- 调试记录：并行跑设备回归导致共享 fixture state 争用，P18-reload_after 曾出现 `unable to act on other processes when embedded` 与 UiAutomation 冲突；改单进程顺序重跑后全绿。E12 本地验收不依赖设备，无需重跑该类失败。
