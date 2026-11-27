# E5：Trace/Scope 泛化到非 fixture 目标（2026-11-27）

## 1. 定位

E5 把 E2（调用关联 bounded trace）与 E3（多源调用作用域）从 fixture SO 泛化到第二个独立 native 模块。按 E4 已验证的 `libc.so` 目标，在一次**类型化 native 主动调用**周围同时挂：

- `native.observe`：`native-enter` / `native-leave` 等符号事件；
- `native.trace`：bounded Stalker trace 事件；
- E1：类型化 call 与预算校验。

目标不是新增 hook，也不是把编排元数据伪装成 raw 事件。所有事实按 `observed` 写入 E0 append-only 账本；`scope_id` / `call_id` 只作为编排关联，`source_call_id` 保留为 task-local，loader 未知时连接强度为 `partial`。

## 2. 文件

- `tools/e5_generalized_scope.py`：E5 内核。
  - `validate_generalized_scope_spec(spec)`：校验 instance/symbol/module/path_fragment、native 返回类型白名单、参数列表、loader_id、事件/预算上限，并构造 E1 native CallSpec 后调用 `validate_call_spec`。
  - `E5GeneralizedScope.run_scope(spec)`：启动 native.observe + native.trace，等 `scoped-trace-armed`，提交并完成一次 E1 native call，收集 native/trace 两源事件，写 `generalized_scope_armed`、`generalized_scope_event`、`generalized_scope_truncated`、`generalized_scope_link`、`generalized_scope_failed`，全部 `observed`。
- `tools/check_e5_generalized_scope.py`：本地验收脚本。
- `artifacts/e5-generalized-scope-acceptance.json`：验收报告。
- `work/e5_probe.py`：一次性诊断脚本（sequential trace 可行性）。

## 3. GeneralizedScopeSpec 关键字段

| 字段 | 含义 |
|---|---|
| `instance_id` / `symbol` / `module` / `path_fragment` | 目标 SO 实例与导出符号 |
| `return_type` / `arguments` / `expected_value` | native 类型化调用契约 |
| `loader_id` | 证据身份元数据，默认 `unknown`；不是调用路由 |
| `duration_ms` / `max_samples` / `max_blocks` / `max_ms` | observe/trace 预算 |
| `max_events` / `wait_margin_ms` | 账本事件上限与等待余量 |
| `budget.timeout_ms` | 单次主动调用超时 |

## 4. E0 账本事件

| event_type | 说明 |
|---|---|
| `e5_capability_gate` | runtime_revision>=3 与 offset spec 校验 |
| `generalized_scope_armed` | scope/call/task 关联已建立 |
| `generalized_scope_event` | native / trace 来源事件（observed） |
| `generalized_scope_truncated` | 事件数超上限时显式截断 |
| `generalized_scope_link` | call/trace/observe 汇总与连接强度 |
| `generalized_scope_failed` | 异常路径（若发生） |
| `active_call_submitted` / `active_call_result` / `call_invalidation` | 由 E1 内核写入，结果/tombstone 均 observed |

## 5. 证据边界

- `loader_id=unknown` ⇒ `completeness=partial`，不得升级为 `observed_scope_link`。
- `call_id` 是 E1 编排 ID；source 事件中的 `call_id` 是 task-local，不视为同一个因果键。
- 不产出 `register_natives` 事件；E5 观察的是调用期间的 native/trace 事实。
- `strlen` 一类无 defined function export 的符号必须显式拒绝，不静默降级。
- bionic `abs` 可解析并类型化调用（E4 已证），但在当前设备上 trace arming 不稳定（若UNC/tiny body 未命中精确地址），因此 E5 trace 验收用 `getpid`；`abs` 的类型化调用仍由 E4 覆盖。

## 6. 实测结果（2026-11-27）

- 验收：`python tools/check_e5_generalized_scope.py --serial 3e6f1443 --output artifacts/e5-generalized-scope-acceptance.json` → `passed=true`，32/32。
- 目标：`libc.so` path `/apex/com.android.runtime/lib64/bionic/libc.so`，与 fixture SO path 不同。
- 证据：`getpid()` 返回当前 pid，`native`+`trace` 两源事件均 observed，unknown loader ⇒ partial；第二次 sequential `getpid` scope 也通过；`max_events=1` 显式截断；`max_events=513`、`max_blocks=8193`、非法 `return_type=i128` 均拒绝；账本全 observed，无 `register_natives` 伪造。
- 关键调试：`abs` 在 sequential scope 下偶发 `scoped-trace-armed` 超时，改用两次 `getpid` scope 验证泛化与可重复性；`i128` 非法返回类型从 `ValueError` 改为 `E5Error`，让验收统一按 E5 非法配置拒绝处理。
- 回归：见 `artifacts/e5-reg-summary.json`（P18 四变体、P1-core 17、E1 16、E2 24、E3 24、E4 18、P17 512/512，全绿）。

## 7. 明确不做

- 不做 debugger 断点/单步/任意内存读写；
- 不做 hard cancel / native crash isolation / 副作用回滚；
- 不做 UI，默认 CLI/JSON/Markdown/RPC；
- 不外发样本/SO/APK/报告；
- 不把 loader identity 未知的 event join 伪装成完整证据链。
