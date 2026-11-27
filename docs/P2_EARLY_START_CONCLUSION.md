# P2 早期启动 / 纯 SO worker 前置结论（2026-11-27）

## 结论先行

P2 的两个前置假设——「引擎最早能否早于 Application onCreate 附加」与「纯 SO worker 能否在目标进程独立建立」——**都已被真机证据证实为成立，而且现有引擎已经具备这两项能力**。因此 P2 不需要重新实现 early-start 或 pure-SO worker 底座。

同时必须修正 P1 阶段的一个判断：`P1_PROBE_CONCLUSION.md` 把「早期 RegisterNatives 事件捕获」移出范围，是因为只用了 `after_application_on_create` 的 attach 视图。A2 探针证明 `before_create_application` 的 startup observation 可以在 `libengine_fixture.so` 加载时捕获 `JNI_OnLoad` 进入——RegisterNatives 事件捕获在现有能力内可做，只是尚未接入统一分析协议/UI。

## 证据（artifacts/p2-a2-early-start.json，passed=true，12/12 检查）

探针：`work/p2_probe_a2.py`，profile SHA256 `1cb3d4651d4940c2f13be715a5fcb9f0060bb955bd88f7bd858b6f58b0171a60`，设备 `3e6f1443`，pid `31310`。

### 阶段时间线（nativeengine-runtime-probe.json）

| phase | elapsed_nanos | control_socket | probe_passed |
|---|---|---|---|
| before_create_application | 333265880829506 | nativeengine.31310 | true |
| before_application_on_create | 333266114009870 | nativeengine.31310 | true |
| after_application_on_create | 333266122226745 | nativeengine.31310 | true |

三个生命周期阶段都已完成 native attach，且每阶段 `libengine_probe.so` 的 load/call/reset 都通过（constructor_initialized=1、sum=42、mixed=16.5、native_pid==pid、remaining_modules=0）。

### 早期 observer 就绪时机

- startup profile 在 `before_create_application` 阶段加载，生成脚本 id=1。
- `ready_elapsed_nanos = 333266105152631`，`gate_returned_elapsed_nanos = 333266105515651`（main-thread gate 未被阻塞）。
- `before_application_on_create` 的 elapsed = 333266114009870，observer 比它早 **8,857,239 ns（约 8.9 ms）** 就绪。
- `stage_before_application_creation`、`ready_within_gate`、`startup_ready_before_application_on_create` 均为 true。

### JNI_OnLoad 被实际观测

- module observer 在窗口内捕获 `libengine_fixture.so`（`path_fragment=/dev.nativeengine.fixture/lib/`）。
- 安装 2 个 hook：`JNI_OnLoad @ libengine_fixture.so+0x2ac88`、`fixture_add @ +0x2aa64`。
- 首个 `p2-symbol-enter` 即 `JNI_OnLoad`（tid=31310），随后 16 次 `fixture_add` 自然调用被配对采样。
- `observer_stopped_cleanly`（hooks=2, errors=0）、`events_not_dropped`、`target_survived` 全部为 true。

## 分支决定

**不做新底座，做能力接线（P2-core）**：

1. 现有 `StartupObservation` + `tools/scripts/startup-native-observer.js` 已经是 before_create_application 的 early-start observer；现有 `NativeSession`/`libengine_probe.so` 已经是纯 SO worker 的最小实现（load/call/reset 全阶段通过、模块计数归零）。
2. 下一步不是再造一个更早的 attach 点或新的 SO worker，而是把这两项能力接到统一分析入口：`startup.events.poll` / `startup.describe` 已有 RPC，缺的是把 `JNI_OnLoad`/RegisterNatives 早期事件与 P1-core 的 native binding 数据模型串起来，并在分析界面展示。
3. 若后续目标需要在 `System.loadLibrary` 之前就挂上 observer，当前 `before_create_application` 仍不证明覆盖所有 SO constructor；那属于更深的 Zygote/ linker 层工作，不纳入 P2-core。

## 回归确认（无新增回归）

- P18 四变体全部 `passed=true`：plain_unload、native_unload、reload_after、same_method。
- P1-core 17 项全部通过：`artifacts/p2-reg-p1-core.json`，`passed=true`。
- P17 九组 512/512 通过：`python work/verify_p2_reg.py` 输出 `TOTAL=512 ALLPASS=True`。
  - 首轮 `resident_native` 曾因 resident state 文件瞬时空读失败、`protocol` 因共享 fixture 生命周期失败；单独重跑后均通过，报告在 `artifacts/p2-reg-*.json`。

## 明确边界

- `before_create_application` 是本构建可达的最早宿主回调，不声称覆盖每个 SO constructor 或 JNI_OnLoad 之前的代码。
- A2 是只读观察：没有主动调用目标函数、没有读写参数/返回值；JNI_OnLoad 事件来自自然执行。
- RegisterNatives 的「事件捕获」需要把 startup observer 与 Java Bridge 的注册路径对齐；本报告只证明早期可观测性成立，不声称该关联已完成。
- hook removal、hard cancel、native crash isolation、side-effect rollback 仍未覆盖。
- 所有 P9–P18、P1-core、P2 前置工作仍未 commit。
