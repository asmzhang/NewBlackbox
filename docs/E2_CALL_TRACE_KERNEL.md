# E2 调用关联的 bounded trace 内核（2026-11-27）

## 1. 定位

E2 不是新的 tracer，也不是完整 debugger。它是 E1 主动调用与现有 bounded native trace 之间的编排层：

- 复用 `TargetSession.start_task({'kind':'native.trace'})` 和现有 scoped trace sink。
- 复用 E1 的类型化调用、预算与 `CallSpec` 校验。
- 把“这次 trace 是为这次 call  armed 的”作为 **observed** 证据写入 E0 账本。
- 不声称 loader/module/offset 未知时形成完整因果链。

## 2. 文件

- `tools/e2_call_trace_kernel.py`
- `tools/check_e2_call_trace_kernel.py`
- `work/verify_e2_reg.py`
- 本地报告：`artifacts/e2-kernel-acceptance.json`、`artifacts/e2-reg-summary.json`

## 3. 数据契约

`TraceSpec` 字段：

| 字段 | 含义 | 边界 |
|---|---|---|
| `instance_id` | SO 实例 | bounded string |
| `symbol` | 被 trace 的导出符号 | bounded string |
| `module` / `path_fragment` | 证据展示用模块身份 | bounded string |
| `max_blocks` | Stalker block 上限 | 1..8192 |
| `max_samples` | 样本上限 | 1..128 |
| `max_ms` | trace 时长上限 | 1..500 |
| `duration_ms` | task 生命周期 | 100..60000 |
| `max_events` | 本地账本事件保留上限 | 1..512 |
| `wait_margin_ms` | trace 收尾等待余量 | 100..30000 |
| `loader_id` | 已知 loader 身份，未知写 `unknown` | bounded string |

## 4. 写入 E0 的 observed 事件

- `e2_capability_gate`：runtime/offset gate。
- `call_trace_armed`：trace task 与 call_id 的编排关联。
- `call_trace_event`：从 `session.events(task_id)` 中筛选 scoped trace 事件后逐条写入。
- `call_trace_link`：call 结果、trace 状态、target_blocks、completeness。
- `trace_event_truncated`：事件数超过 `max_events` 时显式记录，不静默丢弃。
- `call_trace_failed`：trace/call 编排失败时写入。

`call_id` 是编排层的关联元数据，不是 raw Stalker 事件字段；文档和账本都明确记录这一点。

## 5. 证据分级

- 本地 fixture：traced `fixture_trace(10)` 返回 45；trace stopped summary 含 target_blocks。
- `completeness=partial`：当前 `loader_id=unknown`，即使 module/path/offset 已观测，也不冒充 observed-to-observed 完整身份链。
- 不写入 `register_natives` 事件；E2 不把注册事件和 trace 混为一谈。

## 6. 验收

`python tools/check_e2_call_trace_kernel.py --serial 3e6f1443 --output artifacts/e2-kernel-acceptance.json`：

- 24/24 全通过。
- 覆盖：capability gate、traced call 值、trace terminal、trace events observed、call_id 链接、无伪造 register_natives、事件上限截断、max_blocks/max_samples/max_ms/max_events 拒绝、trace batch 预算、非法调用在 arm trace 前拒绝、所有账本事件 observed。

## 7. 回归

P18 四变体、P1-core 17 项、E1 16 项、P17 九组 512/512 全部通过；
严格汇总脚本 `work/verify_e2_reg.py` 输出 `TOTAL=512 ALLPASS=True`，报告 `artifacts/e2-reg-summary.json`。

## 8. 边界

- 不是完整 debugger，不支持断点/单步/任意内存读写。
- 不支持 hard cancel、native crash isolation。
- E2 只做一次 E1 call 对应一个 live native.trace 的线性编排；不并发多个 trace。
- 未知 loader 时只给 partial link；不把启发式来源升级为事实。
- UI 继续后置；默认 CLI/JSON/Markdown/RPC。
- 所有改动未 commit；样本和 so 不外发。
