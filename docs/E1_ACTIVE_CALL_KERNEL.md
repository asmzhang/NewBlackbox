# E1 可编程主动调用内核（2026-11-27）

## 1. 反向审查后的定位修正

E0 账本完成后做了一轮最强反对审查，结论是：**E0 解决的是「可验证」，不是「可分析」**。

unidbg 的核心不是 hook/trace 日志，而是：

- 可编程的主动调用；
- 批量执行；
- 类型化参数与返回值；
- 可控预算/超时；
- 调用结果能进入后续分析。

当前 P18 / P1-core / P2-core-a / P2-core-b 主要是**观察与关联**：记录模块加载、JNI_OnLoad、RegisterNatives、ArtMethod→SO 绑定。如果没有主动调用内核，项目更像「真机事件观测服务」，而不是 unidbg-like 的真机分析内核。

因此下一步不是继续堆 hook，也不是做 UI，而是：

> **E0 作为证据底座保留；E1 是可编程主动调用内核；调用结果/trace 回写 E0。**

## 2. 不要重造已有的原语

现有能力已经足够，E1 是**编排层**，不是新引擎：

| 已有能力 | 位置 | E1 怎么复用 |
|---|---|---|
| Java 同步主动调用 | `engine_session.py::call_java` / `java('invoke')` | 类型化调用入口 |
| Java 异步调用 | `submit_call(kind='java')` / `wait_call` / `cancel_call` | 批量与预算入口 |
| 原生主动调用 | `call_native` / `submit_call(kind='native')` / `module.bind` | 类型化 native 调用 |
| 生命周期/资源 | `release_call` / `release_java` | 调用后清理与失效事件 |
| 绑定视图 | `java_native_binding` | 把调用目标关联到 SO 实例 |
| 证据账本 | `tools/evidence_ledger.py` | 调用结果写回 observed 事件 |

E1 只增加：类型化规格、批量/预算、账本回写、失效语义、能力门控。

## 3. E1 数据契约

### 3.1 调用规格 `CallSpec`

```
{
  "call_id": 本地唯一 id,
  "kind": "java" | "native",
  "target": {
    "class_name", "method", "argument_types", "return_type",
    "static", "loader_id",
    "instance_id", "symbol"        # native 用
  },
  "arguments": [ {"type": "...", "value": ...} ],
  "budget": {
    "timeout_ms": 1..30000,
    "max_calls_per_batch": 1..32,
    "release_after": true
  }
}
```

### 3.2 账本新增事件

| event_type | evidence_level | 含义 |
|---|---|---|
| `active_call_submitted` | observed | 本地提交了什么调用规格 |
| `active_call_result` | observed | 真机返回的值/异常/耗时 |
| `call_invalidation` | observed | 调用被释放/会话失效/资源不再可用（tombstone） |
| `capability_gate` | observed | 当前运行时/架构/offset spec 是否支持 |

### 3.3 join 强度

账本查询必须区分：

- `observed_to_observed`：P2-core-b fnPtr 与 P1-core jniCode 都是 observed，且 loader 一致。
- `partial_join`：关键身份分量缺失（当前 `loader_id=unknown`），只允许部分匹配，不得断言唯一。
- `inferred_join`：仅靠 source 启发式或近似符号，不能作为结论。

## 4. 能力门控（capability gate）

- 运行时：`runtime_revision >= 3` 才允许异步/e1 批量调用；否则返回 `unsupported`，不得静默降级。
- 架构/API：当前只接受 `api33-arm64:jni16/quick24`（`OFFSET_SPEC`）；不匹配返回 `unsupported_offset_spec`。
- 类型：只接受白名单类型（`int / long / boolean / java.lang.String / java.lang.Object / i32 / i64 / pointer` 等已验证类型）；未知类型拒绝。
- 预算：`timeout_ms <= 30000`，`max_calls_per_batch <= 32`；超限拒绝，不截断。

## 5. 明确不做

- 不做完整 debugger（断点/单步/任意内存）。
- 不改变 Java Bridge 的既有语义（现为 npm 6.3.9 原样；多脚本替换限制见 UPSTREAM_MULTI_SCRIPT_LIMIT.md）。
- 不碰用户业务样本，只用自建 fixture 与标准库做验证。
- 不做正式 UI；UI 永久后置为可选增强。
- 不 commit 他人仓库，不外发样本/so。

## 6. 完成条件

1. `tools/e1_call_kernel.py` 提供类型化、预算化、批量化的主动调用 API。
2. `tools/check_e1_call_kernel.py` 产出 `artifacts/e1-kernel-acceptance.json`，证明：
   - Java 类型化调用成功；
   - native 类型化调用成功；
   - 批量预算上限被执行；
   - 调用结果/trace 回写 E0 账本为 observed；
   - 缺失 loader 时 join 标为 partial；
   - 不支持能力返回 `unsupported`，不是错误答案。
3. `tools/evidence_query.py` 支持按 subject / phase / join 强度查询。
4. P18 四变体、P1-core 17 项、P17 9 组 512/512 无回归。
5. 不 commit，不外发样本/so。

## 7. 实测结果（2026-11-27）

| 项目 | 证据文件 | 结果 |
|---|---|---|
| E1 主动调用内核验收 | `artifacts/e1-kernel-acceptance.json` | `passed=true`，16/16 |
| Java 类型化调用 | 同上，`java_typed_call_value` | `Fixture.nativeAdd(20,22)=42` |
| Native 类型化调用 | 同上，`native_typed_call_value` | `fixture_add(i32,i32)=42` |
| 批量/预算 | 同上，`batch_values` / `batch_budget_enforced` / `timeout_budget_enforced` | 三次批量 `3/7/11`；超限与超时预算明确拒绝 |
| 不支持能力 | 同上，`unsupported_type_rejected` / `capability_gate_written_observed` | 未知类型返回 `UNSUPPORTED`；能力门控写入 E0 observed |
| 账本回写 | 同上，`call_results_written_observed` / `tombstones_written` | `active_call_result` observed；`call_invalidation` tombstone observed |
| Join 保守性 | 同上，`missing_loader_join_is_partial` | `loader_id=unknown` 时只给 `partial_join`，不冒充 observed-to-observed |
| 回归汇总 | `artifacts/e1-reg-summary.json` | P18 4/4、P1-core 17/17、P17 512/512，`ALLPASS=true` |

### 7.1 本轮关键 bug 与修复

- native 调用结果在 envelopes 顶层是 `value`，Java 调用结果在 `result`；`E1CallKernel.finish()` 现在同时保留 `result` 与 `value`，`primitive()` 统一剥壳。
- MIUI 设备睡眠/锁屏会让 `fixture_control.start_fixture()` 找不到图标；启动前增加 `KEYCODE_WAKEUP(224)`，并在 `mDreamingLockscreen=true` 时上滑解锁。
- P17 protocol 回归需要活 pid；PowerShell 的 `$PID` 是只读变量，实际脚本变量改为 `$fixturePid`。

### 7.2 边界

- E1 是编排层，不新增 hook、不改 native engine、不改 Java Bridge（npm 6.3.9 原样）。
- 类型白名单只包含已验证类型；复杂对象/数组/字符串编码留待后续 capability extension。
- 账本中的 `call_invalidation` 是资源释放 tombstone，不表示所有历史结果被删除；E0 仍 append-only。
- UI 仍后置；默认编程接口是 CLI/JSON/Markdown/RPC。
