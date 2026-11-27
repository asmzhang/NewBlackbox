# E6：统一可编程分析会话（2026-11-27）

## 1. 定位

E6 把 E0–E5 已验证的能力收敛为一个声明式分析会话：一次 `AnalysisSpec` 描述目标、绑定、主动调用、trace/scope 和预算，`run_analysis()` 在本地完成 `bind → call → trace/scope → evidence → report` 的可复现流水线。

E6 是编排层，不新增 native hook、不修改引擎、不引入网络传输。它复用：

- E0：append-only 证据账本；
- E1：类型化主动调用与预算校验；
- E4：目标/模块/Java binding 适配；
- E5：非 fixture 目标的 native observe + bounded trace scope。

所有事实按 `observed` 写入账本；loader 未知或 join 不完整时只记 `unresolved/partial`，不伪装成完整因果链。

## 2. 文件

- `tools/e6_analysis_session.py`
  - `validate_analysis_spec(spec)`：校验 `AnalysisSpec`、目标类型、参数/返回类型、预算和嵌套 E1/E5 规格。
  - `E6AnalysisSession(session, ledger=None).run_analysis(spec)`：单一 SDK 入口，返回结构化报告。
- `tools/check_e6_analysis_session.py`：本地验收脚本。
- `artifacts/e6-programmable-session-acceptance.json`：本地验收报告。
- `work/verify_e6_reg.py`：严格 UTF-8 回归汇总脚本。

## 3. AnalysisSpec 字段

| 字段 | 含义 |
|---|---|
| `analysis_id` | 本次分析会话 ID |
| `budget.max_targets` | 单次会话最多目标数，1..8 |
| `targets[].id` | 目标唯一 ID |
| `targets[].kind` | `java_binding` / `native` / `native_scope` |
| `targets[].loader_id` | 证据身份元数据，默认 `unknown`；不是调用路由句柄 |
| `java_binding` | `class_name` / `method` / `argument_types` / `return_type`，可选 `call` 做类型化 Java 调用 |
| `native` | `module_name` / `instance_id` / `symbol` / `return_type` / `arguments` / `expected_value` / `path_fragment` |
| `native_scope` | 复用 E5 `GeneralizedScopeSpec`，含 native observe + bounded trace + typed call |
| `budget.timeout_ms` / `max_events` / `max_blocks` 等 | 由 E1/E5 规格继续约束 |

## 4. 输出报告

`run_analysis()` 返回：

- `status` / `analysis_id` / `serial` / `pid` / `offset_spec`
- `spec`：规范化后的 AnalysisSpec
- `targets`：每个目标的结果（binding、subject、call result/value、scope events 等）
- `unresolved`：loader unknown、scope partial、地址未解析等未决项
- `ledger_summary`：账本总数、事件计数、证据等级计数
- `ledger`：完整 append-only 账本记录

## 5. 账本事件

| event_type | 说明 |
|---|---|
| `e6_analysis_started` | 会话开始与目标列表 |
| `e6_target_result` | 单目标成功结果 |
| `e6_target_failed` | 单目标失败（异常路径） |
| `e6_analysis_completed` | 会话完成与未决项计数 |
| `e4_capability_gate` / `e5_capability_gate` / `capability_gate` | 复用 E1/E4/E5 的 capability gate |
| `target_java_binding` / `target_module_evidence` / `target_module_call` | E4 目标与调用证据 |
| `generalized_scope_*` | E5 native scope/trace 证据 |
| `active_call_submitted` / `active_call_result` / `call_invalidation` | E1 调用与 tombstone |

## 6. 证据边界

- `loader_id=unknown` ⇒ 保留为 unresolved/partial，不升级为 `observed_to_observed`。
- `call_id` 是编排 ID；source 事件里的 `call_id` 是 task-local，不是同一个因果键。
- 不产出 `register_natives` 事件；E6 只编排当前 attach 后的 binding/call/scope 事实。
- 非法目标类型、缺字段、超预算显式拒绝；不静默降级。
- 不做 debugger、hard cancel、native crash isolation、副作用回滚或 UI。
- 不外发样本、SO、APK、报告或地址数据。

## 7. 复现命令

```powershell
Set-Location 'D:\work\test\NewBlackbox'
& 'D:\work\test\frida-c\build-verify-client\Scripts\python.exe' -m py_compile tools\e6_analysis_session.py tools\check_e6_analysis_session.py
& 'D:\work\test\frida-c\build-verify-client\Scripts\python.exe' tools\check_e6_analysis_session.py --serial 3e6f1443 --output artifacts\e6-programmable-session-acceptance.json
& 'D:\work\test\frida-c\build-verify-client\Scripts\python.exe' work\verify_e6_reg.py
```

## 8. 实测结果（2026-11-27）

- E6 验收：`artifacts/e6-programmable-session-acceptance.json`，27 项全绿，pid=3185。
- 场景：一个 fixture `java_binding + typed Java call`，一个 libc `native typed call`，一个 libc `native_scope`。
- 关键值：`Fixture.nativeAdd(20,22)=42`；`libc.getpid()=pid`；native scope 同时具有 `native` 与 `trace` 两源事件。
- 账本：43 条记录，全 `observed`；`call_invalidation` tombstone 3 条；无 `register_natives` 伪造。
- 回归：见 `artifacts/e6-reg-summary.json`（P18 四变体、P1-core 17、E1 16、E2 24、E3 24、E4 18、E5 32、P17 512/512）。
- 回归韧性：`tools/check_resident_native.py` 对 resident state 文件的瞬时空读做了容错重试，避免控制器原地重写 state 时的假失败；不改变任何验收断言。
