# E9：泛化矩阵（2026-11-27）

## 1. 定位

E9 面向“真机全栈可编程动态分析工作台”总目标，把已经验证的 E0–E8 能力从“少数样例能跑”收敛为**可查询的能力矩阵**：

- 哪些 SO/实例/符号能解析；
- 哪些能类型化主动调用并取得确定值；
- 哪些能作为 bounded native trace/scope 目标；
- 哪些必须显式拒绝（例如无定义导出的符号）；
- 哪些证据只能是 partial（loader identity / 多实例边界未知时）。

E9 不新增 hook、trace sink、native code、transport 或 UI。它只是把 E4 target adapter、E1 call kernel、E5 generalized scope 组织成矩阵，并把每个结果写回 E0 append-only 账本。

## 2. 文件

- `tools/e9_generalization_matrix.py`
  - `MATRIX_VERSION = "e9-matrix-1.0"`
  - `canonical_plan_hash(matrix)`
  - `validate_matrix_spec(spec)`
  - `E9GeneralizationMatrix.run_matrix(spec)`
- `tools/check_e9_generalization_matrix.py`
  - 本地验收脚本，写 `artifacts/e9-generalization-matrix-acceptance.json`
- `docs/E9_GENERALIZATION_MATRIX.md`

## 3. MatrixSpec

| 字段 | 类型 | 说明 |
|---|---|---|
| `matrix_id` | string | 矩阵 id，必有且 bounded |
| `budget.max_targets` | int | 1..12 |
| `budget.timeout_ms` | int | 1..30000 |
| `targets` | list | 非空，长度 <= max_targets，id 唯一 |

`targets[].kind`：

| kind | 用途 |
|---|---|
| `java_binding` | 读取 P1-core `native_bindings`，得到声明 → jniCode → SO path+offset |
| `native_call` | E4 resolve + E1 类型化调用 |
| `trace_scope` | E5 native observe + bounded trace + E1 call |
| `symbol_rejection` | 预期失败的符号解析，记录 rejected |

报告包含：`matrix_id`、`matrix_version`、`plan_hash`、`kernel_version`、`schema_version`、`offset_spec`、`serial/pid`、`spec`、`targets`、`failures`、`unresolved`、`ledger_summary`、`ledger`。

## 4. 能力分类

| classification | 含义 |
|---|---|
| `java_binding_resolved` | Java native 声明已解析到 SO path+offset |
| `native_callable` | 符号已解析并成功完成类型化调用 |
| `trace_supported` | native observe + bounded trace 在真实调用周围成功观测 |
| `trace_unsupported` | 预期 trace arming 不支持，显式记录 |
| `rejected` | 符号或配置被明确拒绝 |
| `failed` | 非预期失败，导致矩阵 passed=false |

## 5. 证据边界

- 所有账本事件均为 `observed`；推断不会写成 observed。
- `loader_id=unknown` 保持 partial，不升级为完整因果链。
- 多实例边界只通过显式 `instance_id` 表达；不做跨实例推断。
- `call_id` 是编排元数据；source call_id 是 task-local。
- E9 不生成 `register_natives` 事件，不声称补获未捕获的注册参数。
- 不提供 hard cancel、crash isolation、debugger、副作用回滚或 UI。
- 样本、SO、APK、报告与地址数据只在本机。

## 6. 复现命令

```powershell
Set-Location 'D:\work\test\NewBlackbox'
$py='D:\work\test\frida-c\build-verify-client\Scripts\python.exe'
& $py -m py_compile tools\e9_generalization_matrix.py tools\check_e9_generalization_matrix.py
& $py tools\check_e9_generalization_matrix.py --serial 3e6f1443 --output artifacts\e9-generalization-matrix-acceptance.json
```

全量回归沿用 `work\verify_e8_reg.py` 模式，新增 E9 报告后写 `work\verify_e9_reg.py`；protocol 组使用隔离 venv 和 `$fixturePid`（PowerShell `$PID` 只读）。

## 7. 实测结果（2026-11-27）

- E9 acceptance：`artifacts/e9-generalization-matrix-acceptance.json`，`passed=true`，35/35。
- 运行目标：device `3e6f1443`，fixture `libengine_fixture.so`，标准库 `libc.so`。
- `plan_hash=16d31faf35d091353506b19fbde171f64af8b25b0ae866ec6d05d0ffdf645e18`。
- `offset_spec=api33-arm64:jni16/quick24`，`matrix_version=e9-matrix-1.0`。
- 能力类别至少三类：`java_binding_resolved`、`native_callable`、`trace_supported`、`rejected`。
- Java binding：`Fixture.nativeAdd` resolved 到 SO path+offset。
- Native call：fixture `fixture_add(20,22)=42`；libc `getpid()=pid`。
- Trace/scope：libc getpid 同时出现 native 与 trace 两类 source；loader unknown 明确 partial。
- Rejection：libc `strlen` 无定义导出行，显式 rejected。
- E0：账本事件全部 `observed`；无 `register_natives` 伪造；tombstones/writeback 均存在。
- 回归：`artifacts/e9-reg-summary.json`，P18 四变体、P1-core、E1–E8、P17 九组全绿；P17 `TOTAL 512 ALLPASS True`。

调试记录：首次验收因 `check_e9_generalization_matrix.py` 缺少 `EvidenceLedger` import 报 `NameError`；已改为 `from evidence_ledger import EvidenceLedger, OFFSET_SPEC` 后通过。
