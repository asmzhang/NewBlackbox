# E11：批量分析原语（2026-11-27）

## 1. 定位

E11 面向“真机全栈可编程动态分析工作台”总目标，在 E0 证据底座与 E1/E4/E5 调用/作用域内核之上提供**批量分析原语**：

- 批量类型化 Java/native 调用；
- 批量 bounded native trace/scope；
- 主动调用结果的语义标注（声明 → SO path+offset → source → loader_id）；
- 只读内存 dump 能力探测（只判断能力，从不读取/导出任何字节）。

E11 是编排/语义层，不新增 hook、trace sink、native code 或 transport。所有控制/结果记录以 `observed` 写入 E0 append-only 账本。loader identity 未知时保持显式，不升级为完整因果链。所有状态仅在本机，样本/SO/APK/报告/内存 dump 内容不外发。

## 2. 文件

- `tools/e11_batch_analysis.py`
  - `BATCH_VERSION = "e11-batch-1.0"`，`MAX_ITEMS = 16`，`MAX_TIMEOUT_MS = 30000`，`MAX_EVENTS = 512`
  - `validate_batch_spec(spec)`、`probe_memory_dump_capability(session)`、`E11BatchAnalysis.run_batch(spec)`
- `tools/check_e11_batch_analysis.py`：37 项验收，写 `artifacts/e11-batch-analysis-acceptance.json`
- `docs/E11_BATCH_ANALYSIS_PRIMITIVES.md`

## 3. BatchAnalysisSpec

| 字段 | 说明 |
|---|---|
| `batch_id` | bounded 非空字符串 |
| `budget.timeout_ms` | 1..30000 |
| `budget.max_items` | 1..16 |
| `budget.max_events` | 1..512 |
| `budget.release_after` | bool |
| `items` | 非空，<= max_items，id 唯一 |

`items[].kind`：`java_call` / `native_call` / `trace_scope` / `memory_dump_probe`。

能力分类：`native_call_completed` / `java_call_completed` / `trace_scope_completed` / `dump_read_only` / `dump_unsupported` / `failed`。

> F2 迁移（2026-12）：探测到只读内存原语（如 `F2MemoryIntrospection` 包装的会话）时，
> 分类为 `dump_read_only`（此前为 `dump_capability_supported`；裸会话无原语时仍为
> `dump_unsupported`）。E11 的 `memory_dump_probe` 依旧只做能力探测、从不读取字节
> （`no_bytes_attempted=true` 不变）；真正的只读读取见
> [F2_MEMORY_INTROSPECTION.md](F2_MEMORY_INTROSPECTION.md)。

## 4. 证据边界

- E0 账本事件全部 `observed`；推断不写成 observed。
- Java 主动调用路由使用 `loader_id="target"`；证据模型中的 loader identity 由 binding 证据决定，可给出真实 loader，仍不把 unknown 升级为完整链。
- Java 结果在 `result` key（native 在 `value`），且存在 present-but-null 遮蔽，取值时优先非 null 的 result。
- trace_scope 的 `call_id` 是编排元数据；source call_id 为 task-local，不视为同一字段。
- memory dump 仅做能力探测（`no_bytes_attempted=true`），从不读取/导出字节。
- 不提供 hard cancel、signal isolation、memory rollback、完整 debugger、UI。
- 不做 RegisterNatives 事件伪造；E11 账本不写 `register_natives`。

## 5. 复现命令

```powershell
Set-Location 'D:\work\test\NewBlackbox'
$py='D:\work\test\frida-c\build-verify-client\Scripts\python.exe'
& $py -m py_compile tools\e11_batch_analysis.py tools\check_e11_batch_analysis.py
& $py tools\check_e11_batch_analysis.py --serial 3e6f1443 --output artifacts\e11-batch-analysis-acceptance.json
```

## 6. 实测结果（2026-11-27）

- `artifacts/e11-batch-analysis-acceptance.json`，`passed=true`，37/37，`batch_version=e11-batch-1.0`。
- `offset_spec=api33-arm64:jni16/quick24`。
- Java `Fixture.nativeAdd(20,22)=42`，annotation 带真实 loader identity 与 SO path+offset、source=RegisterNatives。
- Native `fixture_add(20,22)=42`；libc `getpid()=pid`；两者 SO path 不同。
- trace_scope：libc getpid 的 sources 含 native+trace，completeness=partial（loader 边界）。
- memory dump：能力探测 `dump_unsupported`，`no_bytes_attempted=true`，无字节导出。
- E0：capability_gate/batch_started/batch_result/dump_capability/batch_completed 全 observed，call invalidation tombstone 存在，无 `register_natives` 伪造。
- 全量回归：`artifacts/e11-reg-summary.json` — P18 四变体、P1-core、E1–E10、P17 九组全绿；P17 `TOTAL 512 ALLPASS True`。

调试记录（均已修复）：
1. `java_call` 的 `loader_id="unknown"` 触发 Java service `STALE_LOADER` → 路由固定 `target`，证据 loader 由 binding 决定。
2. Java 结果 `value` 为 present-but-null → 优先读非 null `result`，再 `primitive()` 解包。
3. `no_memory_dump_bytes` 断言对嵌套 `capability.no_bytes_attempted` 误判 → 改为检查嵌套字段与 dump 记录存在性。
