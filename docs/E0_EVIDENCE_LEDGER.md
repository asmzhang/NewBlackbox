# E0 证据账本 / P2-core-a 安全接线 + P2-core-b 注册事件捕获（2026-11-27）

## 1. 为什么要先做账本，而不是直接做 P2-core 接线

对「P18 完成 → P1-core 完成 → P2 前置完成 → 直接 P2-core 早期接线」这条路线做最强反方审查后，结论是：**成果成立，但跳跃不成立**。

反方不需要否定任何一个已通过的测试，只需指出：现有早期事件和 native binding 之间**没有已被证明的因果边**。若直接把两者画成一条链，就是把推测伪装成证据。

| 反方证据 / 反例 | 推翻力 | 对方案的修正 |
|---|---|---|
| A2 探针的事件是 `p2-module-added` / `p2-symbol-enter`（首个是 JNI_OnLoad），**不是 RegisterNatives 参数事件** | 高 | 早期事件只能记为「模块加载 / 符号进入」；不得标成 `register_natives` |
| P1-core binding 是 `after_application_on_create` 时刻的快照；未调用的 JNIEXPORT 停在 libart trampoline，调用后才解析；`source` 是启发式 | 高 | binding 必须带 `observed_at` 与 `evidence_level`；`source` 标为 inferred，不与 observed 事件同级 |
| 7 个 loader 只有 1 个可加载 fixture，只有 1 个 SO 实例；多 ClassLoader / 多实例歧义未证 | 中高 | 身份键必须含 process_epoch + loader identity + module path+offset，禁止只用类名+方法名 join |
| 若让 L2 成为「唯一事实来源」，动态事实的时序性 / 不完整 / 可修订会被抹平 | 中高 | 改为 append-only 证据账本；binding 只是账本的一个渲染视图 |
| P2-core 接线本身不增加主动调用 / trace 深度 | 中 | 账本接线先行，P3-core / P4-core 仍按原语路线推进 |
| API33 arm64 的 `jniCode=16` / `quickCode=24` 是固定偏移 | 中 | 记录 offset spec 来源，加 capability gate；换 API/架构必须重新验证 |

**重新评估后的锁定路线**：先建 E0 append-only 证据账本，再让 P2-core 成为它的第一个消费者。不是继续堆 hook，也不是直接接线。

## 2. 账本 schema（append-only）

每条记录是不可变的，只能追加，不能修改或删除。字段：

| 字段 | 含义 | 约束 |
|---|---|---|
| `event_id` | 稳定唯一 id | `<namespace>:<seq>`，同 namespace 内单调 |
| `observed_at` | 观测时刻 | 用相对时间 `elapsed_nanos`（阶段时钟）或 ISO 时间；必须注明来源 |
| `phase` | 生命周期阶段 | `before_create_application` / `before_application_on_create` / `after_application_on_create` / `attached` / `unknown` |
| `source` | 观测来源 | `startup-observer` / `java-service.native_bindings` / `register-natives-hook`（P2-core-b） / `manual` |
| `event_type` | 事件类型（**事实类别，不含推断**） | `module_loaded` / `symbol_enter` / `observer_ready` / `observer_stopped` / `native_binding_snapshot` / `register_natives`（P2-core-b 才有） |
| `subject` | 主体身份 | 见第 3 节身份键 |
| `evidence_level` | 证据等级 | `observed` / `inferred` / `unknown` |
| `raw` | 原始 payload | 逐字保留，不清洗、不改写 |

**分级原则**：

- `observed`：探针真实看到的原始事实（模块被加载、某地址被进入、某时刻读到某指针）。
- `inferred`：由 observed 推导出的解释（例如 `source=RegisterNatives/medium`、把某 jniCode 归到某 SO 实例）。
- `unknown`：缺证据，显式留空，不用猜测填充。

把早期 `symbol-enter(JNI_OnLoad)` 记成 `event_type=register_natives` 是**禁止**的——那会把 observed 事件偷换成 inferred 结论。

## 3. 身份键（禁止只按类名+方法名 join）

统一身份键由下列分量拼接，缺一即用 `unknown` 占位，不得省略：

```
process_epoch
  + loader identity (loader_id / identity_hash / loader toString)
  + class_name + method name + argument_types + return_type (jni_descriptor)
  + so_instance.path + so_instance.offset
```

- `process_epoch`：`pid` + 启动批次（以 `nativeengine-runtime-probe.json` 的 pid / startup profile SHA256 标识），避免跨进程拼接。
- `loader identity`：class-factory 的 `loader_id`、反射的 `identity_hash`、`loader.toString()` 三者都保留。
- `module path+offset`：ASLR 下 base 会变，只有 `path + offset` 才是稳定身份；裸地址只作 raw 证据。
- 单一 loader、单一 SO 实例的事实（当前 fixture）不能推广为多实例结论；账本保留完整键，为将来多实例留位。

## 4. P2-core-a / P2-core-b 边界

### P2-core-a（本次实现，安全接线）

- 从 `artifacts/p2-a2-early-start.json` 导入 startup 事件，逐条记为 `observed`。
- `p2-module-added` → `event_type=module_loaded`；`p2-symbol-enter` → `event_type=symbol_enter`；`JNI_OnLoad` 只是符号名，**不是** RegisterNatives 事件。
- 从 `p1-core-acceptance.json` / `p2-reg-p1-core.json` 导入 binding 快照：地址和 SO 归属为 `observed`（某时刻读到），`source` / `source_confidence` 为 `inferred`。
- 账本只追加和查询，**不做因果 join**；跨来源的记录并列存放，UI/视图层才决定是否关联。

### P2-core-b（后续，未实现）

- 真正 hook `RegisterNatives` / ART 注册路径，解析 `class / name / sig / fnPtr / loader`。
- 只有拿到 fnPtr 与 loader 后，才允许写 `event_type=register_natives` 的 observed 事件。
- 到那时才能把「注册事件」与 binding 视图做有证据的关联。

### P2-core-b 实测更新（2026-11-27）

- 探针：`work/p2_probe_b.py`；报告：`artifacts/p2-core-b-registernatives.json`；`passed=true`，10/10，pid=22451。
- 真实事件：hook `RegisterNatives`（libart.so+4480004）后捕获 4 条 `p2-register-native`，全部属于 `libengine_fixture.so`；其中 `nativeAdd (II)I` fnPtr offset = **175648**。
- 账户账本导入：`tools/evidence_ledger.py::import_register_natives`；验收 `tools/check_p2_core_b.py` → `artifacts/p2-core-b-ledger.json`，`passed=true` 9/9；账本内 `register_natives` observed 事件 4 条，`symbol_enter` 17 条仍保持 symbol_enter，未伪造注册事件。
- 关键闭合：P2-core-b 的 observed `RegisterNatives fnPtr path+offset` 与 P1-core 的 observed binding `jniCode path+offset` 对 `nativeAdd` 完全一致（offset 175648），这是 observed-to-observed join，不是推断。
- 边界：探针通过 JNI `GetEnv` + `JNIEnv` function table slot 215 hook RegisterNatives；此路径未解析 loader identity，账本中 `loader_id=unknown` 是显式未知，不得推测填入。
- 回归确认：P18 四变体全过（pid 22792/23079/23354/23647）；P1-core `artifacts/p2-core-b-reg-p1core.json` passed=true 17/17；P17 九组 `artifacts/p2-core-b-reg-*.json` 经 `work/verify_p2_core_b_reg.py` 复核 `TOTAL=512 ALLPASS=True`。

## 5. capability gate（偏移假设的护栏）

- P1-core 与账本导入当前固定 API 33 / arm64：`ArtMethod+16 = jniCode`、`+24 = quickCode`，来源为 `work/p1_probe_b.py` 的真机证据与 `android.js` 的 `getArtMethodSpec`。
- 每条 binding 快照必须记录 `offset_spec = "api33-arm64:jni16/quick24"`，换 API / 架构必须重新验证后才可改此值。
- `quickCode` 落在 libart 的一律记为 `is_art_trampoline=true`，不得当 native 地址。
- nearest export 仅 `distance==0` 采纳为 `symbol_name`；`distance>0` 一律 `symbol_name=null`，只保留 `path+offset`。

## 6. 明确不做

- 不声称捕获了早期 RegisterNatives 参数事件（那是 P2-core-b）。
- 不把 inferred 的 `source` 当 observed 事实。
- 不覆盖 JNI_OnLoad 之前的每个 SO constructor（需更深的 Zygote/linker 工作）。
- 不引入完整 debugger（断点/单步/任意内存）、不退回静态仿真。
- 不 commit，不移动/删除工作区，不外发样本或 so。

## 7. 验收与证据索引

- 账本实现：`tools/evidence_ledger.py`（EvidenceLedger：append/query/import_startup/import_binding）。
- 验收脚本：`tools/check_e0_ledger.py`，报告 `artifacts/p2-core-a-ledger.json`。
- 本地查询面：`tools/evidence_query.py`（`--event-type` / `--evidence-level` 只读查询；当前已在 `artifacts/e0-query-bindings.json`、`artifacts/e0-query-inferred.json` 产出样例）。
- 输入证据：`artifacts/p2-a2-early-start.json`（passed, 12/12）、`artifacts/p1-core-acceptance.json`、`artifacts/p2-reg-p1-core.json`（passed, 17/17）。
- 回归要求：P18 四变体、P1-core 17 项、P17 9 组 512/512 全绿。

### 实测结果（2026-11-27）

- E0 账本验收：`artifacts/p2-core-a-ledger.json`，`passed=true`，18/18。账本共 33 条：`observed` 27、`inferred` 6、`unknown` 0；`register_natives` 事件 0 条（P2-core-a 未伪造注册事件）。JNI_OnLoad 17 次 `symbol_enter` 全部保留 `classification_note="symbol_enter only; NOT register_natives"`。
- P18 四变体：plain_unload / native_unload / reload_after / same_method 全部 `passed=true`。same_method `after.value=142`（42+100 的第二条链保留）。
- P1-core：`artifacts/p2-core-a-reg-p1core.json`，`passed=true`，17/17。
- P17 九组：`python work/verify_e0_reg.py` 输出 `TOTAL=512 ALLPASS=True`（22/26/101/61/45/158/69/19/11）。
- 稳定性修复：`tools/fixture_control.py` 在启动前发 `KEYCODE_WAKEUP`（keyevent 224）并对 fixture 图标做 10 次重试；此前设备休眠导致 uiautomator 只看到 keyguard、图标查找 `StopIteration`，与引擎无关。另修复 protocol 回归脚本误用 PowerShell 只读变量 `$PID` 的调用侧问题（改用 `$fixturePid`）。

> 历史文档 `PANORAMA.md`、`NEXT_PLAN.md` 仍停留在 P17，`P2_EARLY_START_CONCLUSION.md` 仍写「直接做 P2-core」。本文件是反向审查后的修正，**不覆盖旧历史**，只声明后续判断以本文件为准。
