# E3 多源调用作用域（CallScope）内核

## 1. 定位

E3 在 E1（可编程主动调用）和 E2（调用关联 bounded trace）之上，再包一层多源观察作用域：

- 一次 Java native 方法调用（`Fixture.nativeAdd(20, 22)`）
- 周围同时挂载三类既有原语（不新增 hook、不改 native 引擎）：
  - `java.observe`：Java 层 native 声明入口
  - `native.observe`：解析后的 native 符号
  - `native.trace`：该符号的 bounded Stalker trace
- 三类来源事件按 `observed` 写入 E0 账本，用 `scope_id` 与 E1 `call_id` 关联。

E3 是编排层，不是新引擎；不把编排元数据伪装成运行时因果证据。

## 2. 文件

- `tools/e3_call_scope.py`：E3 内核与 `ScopeSpec` 校验
- `tools/check_e3_call_scope.py`：本地验收（24 项）
- `artifacts/e3-kernel-acceptance.json`：验收报告
- `docs/E3_CALL_SCOPE.md`：本文

## 3. ScopeSpec 关键字段

| 字段 | 含义 | 约束 |
|---|---|---|
| `instance_id` | 目标 SO 实例 | 有界字符串 |
| `class_name` / `method` / `argument_types` | Java native 声明 | 精确签名，类型白名单 |
| `symbol` / `module` / `path_fragment` | native 侧目标 | 有界字符串 |
| `loader_id` | 证据身份键 | 默认 `unknown`，未知时 completeness=partial |
| `duration_ms` | task 时长 | 100..60000 |
| `max_blocks`/`max_samples`/`max_ms` | trace 预算 | 1..8192 / 1..128 / 1..500 |
| `max_events` | E3 事件上限 | 1..512，超出显式截断 |
| `budget.timeout_ms` | 调用超时 | 1..30000 |
| `call_loader_id` | 仅用于调用路由 | 默认 target，与证据 `loader_id` 解耦 |

## 4. E0 observed 事件

| 事件 | 含义 |
|---|---|
| `e3_capability_gate` | runtime_revision>=3 与 offset_spec 校验 |
| `call_scope_armed` | 三源 task 就绪 + E1 call 提交 |
| `call_scope_event` | java/native/trace 来源事件，逐条 observed |
| `scope_event_truncated` | 超出 max_events 的显式截断 |
| `call_scope_link` | scope_id/call_id 关联、completeness、来源统计 |
| `call_scope_failed` | 异常终止 |

## 5. 证据分级

- 所有 E3 事件 `evidence_level=observed`。
- `loader_id=unknown` 或缺少 module path+offset 时，`completeness=partial`，不冒充完整证据链。
- 来源事件的 `call_id` 是 task-local，不等于 E1 `call_id`；`call_scope_link.link_rule` 明确说明这是编排关联，不是运行时同号。
- E3 不产出 `register_natives` 事件（该事件只由 P2-core-b 真实捕获产生）。

## 6. 关键修复记录

1. `STALE_LOADER`：ScopeSpec 的 `loader_id` 是证据身份键，不是调用路由 handle；调用路由固定用 `call_loader_id='target'`。
2. Java 调用结果在 `result`，不在顶层 `value`；E3 校验 Java 值时读 `result`，避免把 present-but-null 的 `value` 当结果。

## 7. 实测结果（2026-11-27）

- `check_e3_call_scope.py --serial 3e6f1443`：passed=true，24/24，pid=26167。
- `Fixture.nativeAdd(20,22)=42`；三类来源事件齐备；unknown loader 为 partial。
- 事件上限截断（max_events=1）显式记录；blocks 8193 / events 513 / 非法返回类型 `i128` 均拒绝。
- 账本所有事件 observed，未伪造 register_natives。
- 回归：P18 四变体、P1-core 17/17、E1 16/16、E2 24/24、P17 九组 512/512。

## 8. 边界

- 不是 debugger：无断点/单步/任意内存读写。
- 无 hard cancel / crash isolation；三个 task 线性编排，trace 任一时刻最多一个 live。
- UI 永久后置；默认 CLI/JSON/Markdown/RPC。
- 所有改动未 commit；样本/SO/结果不出本机。
