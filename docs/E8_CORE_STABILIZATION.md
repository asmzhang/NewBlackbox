# E8：分析内核固化（2026-11-27）

## 1. 定位与总目标路线

总目标：把 NewBlackbox 做成**真机上的全栈可编程动态分析工作台**——保留 unidbg “能直接调 SO、能 hook、能 trace”的原语，但执行环境换成真实 Android App 进程的 ART / native runtime，并覆盖 Java ↔ ART ↔ native ↔ SO ↔ 运行时事件完整链路。

按优先级排列的后续阶段：

| 优先级 | 阶段 | 阶段目标 | 完成判据 |
|---|---|---|---|
| P0 | E8 内核固化 | 把 E0-E7 从验收脚本收敛为稳定本地分析内核与失败语义层 | 版本/schema、统一失败语义、统一报告索引、facade；旧验收仍全绿 |
| P1 | E9 泛化矩阵 | 从 fixture + libc 扩到更多 SO/API/loader/多实例/复杂符号 | 能力矩阵，明确可调用/可 trace/不可解析/需拒绝；unknown 不伪装完整链 |
| P2 | E10 可控执行 | hard cancel、native crash isolation、副作用回滚、资源预算边界 | 支持/不支持边界明确；超时/崩溃/泄漏可审计；不破坏 P18 owner |
| P3 | E11 批量分析原语 | 批量调用、批量 trace、内存 dump、FART 式主动调用与语义标注 | 一次 campaign 批量驱动；结果进入 E0；可导出本地语义报告 |
| P4 | E12 本地工作台 | campaign 索引、查询 CLI、报告导航、可复现导出 | 按 campaign_id/plan_hash/事件类型/目标查询；JSON/Markdown/RPC 稳定 |
| P5 | E13 UI（条件触发） | 手机/PC 可视化界面 | 仅用户明确要求时启动；默认不做 |

E8 只做 P0：固化，不新增 hook、trace、native code 或 UI。

## 2. 文件

- `tools/e8_analysis_kernel.py`
  - `KERNEL_VERSION` / `SCHEMA_VERSION`
  - `capabilities()`：版本、能力清单、runtime 约束、offset_spec。
  - 统一失败类型：`SPEC_ERROR` / `BUDGET_EXCEEDED` / `UNSUPPORTED` / `CAPABILITY_FAILED` / `RUNTIME_ERROR` / `CALL_FAILED` / `SCOPE_FAILED`。
  - `E8KernelError` 及 `normalize_error(exc)`：把 E1/E4/E5/E6/E7 异常映射到统一 kind。
  - `report_index(artifacts_dir)`：统一本地报告索引。
  - `E8AnalysisKernel(session, ledger=None)`：`run_analysis(spec)` / `run_campaign(spec)` facade，复用 E6/E7，不重造。
- `tools/check_e8_analysis_kernel.py`：本地验收，写 `artifacts/e8-kernel-acceptance.json`。
- `work/verify_e8_reg.py`：本地严格 UTF-8 回归汇总（gitignored）。

## 3. 统一失败语义

| kind | 来源 | 含义 |
|---|---|---|
| `SPEC_ERROR` | E1/E6/E7 spec/validate 异常 | 输入非法，未执行任何调用 |
| `BUDGET_EXCEEDED` | budget 异常 | 预算/上限非法，未执行或已显式拒绝 |
| `UNSUPPORTED` | runtime/capability/offset/type 不支持 | 明确拒绝，不尝试伪装 |
| `CAPABILITY_FAILED` | capability gate 失败 | 环境/版本不满足 |
| `RUNTIME_ERROR` | session/RpcError 等外部失败 | 运行时连接或协议错误 |
| `CALL_FAILED` | E1 调用失败 | 主动调用失败 |
| `SCOPE_FAILED` | E5 scope 失败 | observer/trace scope 失败 |

所有失败由 `normalize_error()` 统一转换；facade 不吞掉异常，而是在异常上携带 `kind` 与 `kernel_version`。

## 4. 报告索引

`report_index(artifacts_dir)` 扫描本地 `artifacts/*.json`，按文件名与内容识别 E1-E7/P17/P18 报告类型，输出：

- `kernel_version` / `schema_version`
- `artifacts_dir`
- `reports`: 每项含 `path`、`report_type`、`passed`、`checks_count`、`pid`、`plan_hash`（如有）、`offset_spec`（如有）。

索引只读，不修改报告，不外发。

## 5. 证据边界

- E8 不新增 E0 事件；仅复用 E6/E7 的 observed 事件。
- `loader_id=unknown` 保持 partial/unresolved。
- `call_id` 仍是编排元数据；source call_id 仍是 task-local。
- 不生成 `register_natives` 事件。
- 不提供 hard cancel、crash isolation、debugger、副作用回滚或 UI。
- 样本、SO、APK、报告与地址数据只在本机。

## 6. 复现命令

```powershell
Set-Location 'D:\work\test\NewBlackbox'
& 'D:\work\test\frida-c\build-verify-client\Scripts\python.exe' -m py_compile tools\e8_analysis_kernel.py tools\check_e8_analysis_kernel.py
& 'D:\work\test\frida-c\build-verify-client\Scripts\python.exe' tools\check_e8_analysis_kernel.py --serial 3e6f1443 --output artifacts\e8-kernel-acceptance.json
& 'D:\work\test\frida-c\build-verify-client\Scripts\python.exe' work\verify_e8_reg.py
```

## 7. 实测结果（2026-11-27）

- E8 验收：`artifacts/e8-kernel-acceptance.json`，`passed=true`，19/19 checks。
  - `kernel_version=e8-kernel-1.0`
  - `schema_version=e8-report-schema-1.0`
  - `offset_spec=api33-arm64:jni16/quick24`
  - facade 以 libc `getpid` 类型化调用通过，返回值等于目标 pid。
  - 统一拒绝路径验证：非法 `return_type=i128` 被 `SPEC_ERROR/UNSUPPORTED` 拒绝。
  - `report_index` 能索引本地报告且容忍非 object JSON（记为 `error=non_object_report`）。
- 全量回归：`artifacts/e8-reg-summary.json`，`TOTAL=512 ALLPASS=True`，所有行 `ok=true`。
  - P18 四变体：plain_unload / native_unload / reload_after / same_method 全通过。
  - P1-core 17、E1 16、E2 24、E3 24、E4 18、E5 32、E6 27、E7 29 全通过。
  - P17 九组：22 / 26 / 101 / 61 / 45 / 158 / 69 / 19 / 11 = 512 checks 全通过。
- 调试记录：
  - `normalize_error()` 对普通 `RuntimeError("BUDGET_EXCEEDED")` 正确返回 `RUNTIME_ERROR`；测试改为带 `kind="E6_BUDGET_EXCEEDED"` 的真实形态后通过。
  - `report_index()` 初版假设所有 artifacts JSON 都是 object；实测存在 list 报告，已改为记录 `error=non_object_report` 并继续索引。
- 边界不变：E8 不新增 hook/trace/native code/UI；不把 loader unknown 伪装成完整证据链；不外发样本、SO、APK 或报告。
