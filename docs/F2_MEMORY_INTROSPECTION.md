# F2：只读内存内省（Read-only Memory Introspection）

## 1. 定位

F2 在 E11 的 dump **能力探测**之上落地真正的**只读读取**：对已知区域/符号
（模块表、模块范围、导出符号）做有界、只读的内存读取。能力声明从
`dump_unsupported` 迁移为 `dump_read_only`；全程零写入目标内存，读取字节
不出本机（账本/报告/导出只落 sha256+长度等元数据）。

- 不新增 hook、trace sink、native code、transport：读取复用既有
  `script.load / script.post / events.poll` 托管脚本通道与 GumJS 的
  `Memory.readByteArray` / 模块枚举 API。
- 不做地址空间扫描、不做批量 dump、不提供写内存/改页保护/分配能力
  （`engine.describe` 的 `arbitrary_memory: false` 边界保持不变）。
- 主动读取只对自有 engine-fixture（`libengine_fixture.so`）与 libc 第二目标
  验证；用户 APK 靶子不新增读取，仍只走既有透明兼容回归。

## 2. 文件

- `tools/scripts/memory-introspection.js`：设备端只读内省脚本。只有四个命令：
  `modules`（分页枚举模块）、`module_ranges`（按名取模块范围）、`read`
  （按地址读 ≤4096 字节）、`symbol`（按模块+导出符号读 ≤4096 字节）。
  `recv` 监听器在派发前重装（与 java-service.js 同一契约），单条命令失败
  不会吃掉监听器。
- `tools/f2_memory_introspection.py`：PC 端内核 `F2MemoryIntrospection`。
  - `MEMORY_VERSION = "f2-memory-1.0"`，`MAX_READ_BYTES = 4096`，
    `MAX_MODULES = 512`，`MODULE_PAGE = 128`
  - `list_modules / module_ranges / read_memory / read_symbol` 四个原语
  - `capability_declaration()`：经 E11 的 `probe_memory_dump_capability`
    声明 `dump_read_only`
  - 每次读取在落账本前先归约为 `sha256 + length`；字节只存在于调用进程的
    返回 dict（`bytes` 键），不进账本、不进报告、不进导出。
- `tools/check_f2_memory_introspection.py`：48 项验收，写
  `artifacts/f2-memory-introspection-acceptance.json`。
- `docs/F2_MEMORY_INTROSPECTION.md`（本文）。

## 3. 零写入的机械保证

`FORBIDDEN_WRITE_TOKENS`（内核与验收共用同一清单）覆盖全部已知写/改保护/
分配/挂载 API 名（writeByteArray、writeU8..writePointer、Memory.protect、
.protect(、Memory.alloc、Interceptor、Stalker、Java.perform/use、malloc、
mmap、dlopen）。三层强制：

1. 验收脚本 grep 磁盘上的脚本源文件；
2. 验收脚本断言脚本源含 `Memory.readByteArray` 与 `Process.enumerateModules`；
3. 内核 `start()` 在加载前对**即将加载的同一份源**再查一遍，出现任何写标记
   直接抛 `F2MemoryError`。

零写入声明是机械检查出来的，不是注释承诺出来的。

## 4. 通道与边界

- 命令/响应经托管脚本通道按 `request_id` 配对；响应事件
  `f2-memory-response` 必须小于桥接层 32768 字节消息上限
  （`native-instrumentation/src/bridge.c` `MAX_MESSAGE_BYTES`），超限事件会被
  静默丢弃——因此模块枚举分页（每页 128 条），PC 内核走页直到取完。
- 读失败（未映射地址、符号不存在、长度越界）是**结构化 observed 错误**
  （`f2_memory_error` 账本事件），不升级、不伪造；错误后会话仍可继续读取。
- 长度/地址越界在 PC 侧先拒（`F2SpecError`），不打到设备。
- 证据语义照旧：全部账本事件 `observed`；推断不写成观测。

## 5. 能力声明变化

| 位置 | 变化 |
|---|---|
| `e11_batch_analysis.probe_memory_dump_capability` | 有只读内存原语时分类从 `dump_capability_supported` 迁移为 `dump_read_only`；无原语仍为 `dump_unsupported`；探测本身依旧 `no_bytes_attempted=true` |
| `nb.py capabilities` | 新增 `dump_capability: "dump_read_only"`、`memory_read_primitives`、`memory_writes: false`、`memory_bytes_local_only: true`；`no_memory_dump_bytes` 保持 true（导出仍只有元数据） |
| E11 批量层 | 不变：E11 的 `memory_dump_probe` 仍只做能力探测；把 F2 内核作为会话传入时探测即得 `dump_read_only` |

## 6. 验收（48 项，设备 3e6f1443）

```powershell
Set-Location 'D:\work\test\NewBlackbox'
$py='D:\work\test\frida-c\build-verify-client\Scripts\python.exe'
& $py tools\check_f2_memory_introspection.py --serial 3e6f1443 --output artifacts\f2-memory-introspection-acceptance.json
```

覆盖：零写入 grep、`dump_read_only` 迁移（E11 探针对内核 = `dump_read_only`，
对裸会话 = `dump_unsupported`）、nb.py 能力声明、模块分页枚举（含 fixture 与
libc）、ELF 魔数与 e_machine=183（arm64）observed 读取、符号读取
（fixture_add / getpid）、重复读 sha256 一致、整页 4096 字节读取、未映射地址
结构化错误且会话存活、未知符号 SYMBOL_NOT_FOUND、长度/地址越界 PC 侧拒绝、
账本全 observed、账本/报告不含读取字节（`bytes_hex`/`bytes` 键扫描）。

## 7. 实测结果

- `artifacts/f2-memory-introspection-acceptance.json`：`passed=true`，48/48。
- fixture 模块 ELF 头 observed：`7f 45 4c 46 02 01 01`，e_machine=183；
  `fixture_add`、`getpid` 符号读取与重复读一致。
- 全量回归：`F2-introspection` 阶段并入 `tools/regression/run_regression.py`
  （F1-integrity 之后、E12 之前），见 `artifacts/regression-summary.json`。

调试记录（均已修复）：
1. 模块全量列表单事件 ~33KB 超过桥接层 32768 字节上限被**静默丢弃** →
   改为每页 128 条的分页响应。
2. GumJS `recv` 监听器是一次性的：第一条命令消费后第二条命令永远收不到 →
   监听器在派发前重装（java-service.js 同款契约）。
3. ELF `e_machine` 在 ELF64 头部偏移 0x12（不是 0xC0）。