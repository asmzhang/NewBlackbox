# E10：可控执行内核（2026-11-27）

## 1. 定位

E10 面向“真机全栈可编程动态分析工作台”总目标，在 E1–E9 已验证的调用、绑定、trace、scope、campaign 原语之上补齐**可控执行边界**。E1 已经能主动调用，E2/E3/E5 能带 trace/scope，E7/E8 能编排与固化；但它们都默认“执行过程可控”。E10 把这个默认显式化：

- 哪些取消是真支持，哪些必须明确拒绝；
- 哪些异常只做会话边界隔离，不伪称 native crash containment；
- 副作用回滚只能做到资源释放/调用失效/tombstone，不做内存撤销；
- timeout / max_operations / max_events /非法类型必须在执行前明确拒绝。

E10 是语义与编排层，不新增 hook、trace sink、native code、transport 或 UI。所有控制动作按 observed 写入 E0 append-only 账本。

## 2. 文件

- `tools/e10_controlled_execution.py`
  - `CONTROL_VERSION = "e10-control-1.0"`
  - `validate_control_spec(spec)`
  - `E10ControlledExecution.run_controlled(spec)`
  - 统一失败 kinds：`SPEC_ERROR`、`BUDGET_EXCEEDED`、`UNSUPPORTED`
- `tools/check_e10_controlled_execution.py`
  - 本地验收，写 `artifacts/e10-controlled-execution-acceptance.json`
- `docs/E10_CONTROLLED_EXECUTION.md`

## 3. ExecutionControlSpec

| 字段 | 类型 | 说明 |
|---|---|---|
| `control_id` | string | bounded 非空 id |
| `controls` | list[string] | 声明的控制语义 |
| `budget.timeout_ms` | int | 1..30000，统一超时预算 |
| `budget.max_operations` | int | 1..8 |
| `budget.max_events` | int | 1..512 |
| `budget.release_after` | bool | 执行后释放 |
| `operations` | list | 非空，<=max_operations |

`operations[].kind`：

| kind | 含义 |
|---|---|
| `call` | 正常 E1 类型化调用 |
| `cancel_call` | 提交后通过既有 `call.cancel` 做协作取消 |
| `hard_cancel` | **明确拒绝**：当前 runtime 不支持硬取消 |
| `reject_call` | 预算/语义拒绝，不执行 |
| `symbol_rejection` | 符号解析/定义缺失的预执行拒绝 |

支持的语义：`cooperative_cancel`、`budget_guard`、`resource_release`、`boundary_isolation`。
明确不支持：`hard_cancel`、`memory_rollback`、`signal_isolation`。

## 4. E0 账本事件

| event_type | 含义 |
|---|---|
| `e10_capability_gate` | 控制能力门（runtime/offset/控制边界） |
| `e10_control_started` | 方案开始执行 |
| `e10_cancel_requested` | 协作取消已提交 |
| `e10_control_rejected` | 预算/硬取消/预执行拒绝 |
| `e10_boundary_isolation` | 会话边界隔离；不声称 native crash containment |
| `e10_control_result` | 单个控制操作的 observed 结果 |
| `e10_rollback_recorded` | 资源释放/调用失效/tombstone 回滚记录 |
| `e10_control_failed` | 非预期控制失败 |
| `e10_control_completed` | 方案完成 |

全部为 `observed`。E10 不生成 `register_natives` 事件。

## 5. 证据边界

- `hard_cancel` 当前 runtime 不支持；任何请求必须显式拒绝，不伪称已实现。
- native crash isolation 仅是会话边界检测/隔离，不声称阻止 SIGSEGV/SIGBUS 或恢复进程。
- side-effect rollback 是资源释放、调用失效和 tombstone 记录，不是内存撤销。
- loader identity 未知仍保持 partial；不把控制事件升级为完整因果链。
- call_id 仍是编排元数据；source call_id 仍是 task-local。
- 不提供 debugger、任意内存读写或 UI。
- 样本、SO、APK、报告与地址数据只在本机。

## 6. 复现命令

```powershell
Set-Location 'D:\work\test\NewBlackbox'
$py='D:\work\test\frida-c\build-verify-client\Scripts\python.exe'
& $py -m py_compile tools\e10_controlled_execution.py tools\check_e10_controlled_execution.py
& $py tools\check_e10_controlled_execution.py --serial 3e6f1443 --output artifacts\e10-controlled-execution-acceptance.json
```

全量回归沿用 `work\verify_e9_reg.py` 模式，新增 E10 报告后写 `work\verify_e10_reg.py`；protocol 组使用隔离 venv 和 `$fixturePid`（PowerShell `$PID` 只读）。

## 7. 实测结果（2026-11-27）

- E10 验收：`artifacts/e10-controlled-execution-acceptance.json`，`passed=true`，29/29 checks。
  - 运行目标：device `3e6f1443`，libc `getpid` 类型化调用。
  - `control_version=e10-control-1.0`，`offset_spec=api33-arm64:jni16/quick24`。
  - 正常调用 `getpid()=pid` 完成；协作取消提交并写 `e10_cancel_requested`。
  - `hard_cancel` 显式拒绝（kind=`UNSUPPORTED`），不伪称已实现。
  - 非法 return_type `i128` 与 timeout=0 在执行前被拒绝。
  - 符号拒绝（strlen 无定义导出）记为预执行边界隔离。
  - 账本全部 `observed`，无 `register_natives` 伪造，无 `memory_rollback` 声称，rollback 记录为 tombstone。
  - 所有控制边界执行后会话仍可用。
- 全量回归：`artifacts/e10-reg-summary.json`，`TOTAL=512 ALLPASS=True`，所有行 `ok=true`。
  - P18 四变体、P1-core 17、E1 16、E2 24、E3 24、E4 18、E5 32、E6 27、E7 29、E8 19、E9 35 全通过。
  - P17 九组：22 / 26 / 101 / 61 / 45 / 158 / 69 / 19 / 11 = 512 checks 全通过。
- 调试记录：验收脚本首轮对 E1 抛出的 `UnsupportedError("unsupported native type: i128")` 未捕获（只捕了 E10 自己的 UnsupportedError）；已补 `from e1_call_kernel import UnsupportedError as E1UnsupportedError` 并纳入 except 后通过。
- 边界不变：E10 不新增 hook/trace/native code/UI；hard cancel、signal isolation、memory rollback 均显式不支持；不外发样本、SO、APK 或报告。
