# E4 泛化验证与可复现分析包（2026-11-27）

## 定位

E4 把 E0–E3 从单一 fixture 目标扩展到两个不同的 native 模块路径，验证“观察 → 绑定 → 主动调用 → 账本回写”不是只对 `libengine_fixture.so` 偶然成立。

E4 不是新增 hook，也不是 UI 功能。它复用已提交的引擎能力：

- E0 append-only 证据账本；
- P1-core `native_bindings`；
- E1 类型化主动调用内核；
- 现有 `modules` / `resolve` / `call.submit` RPC。

目标是把这些能力包装成一个目标适配器，并用标准库 `libc.so` 作为第二个独立 native 模块目标。

## 文件

- `tools/e4_target_adapter.py`
  - `E4TargetAdapter(session, ledger=None)`
  - `capability_gate()`
  - `discover(module_name, path_fragment=None)`
  - `native_evidence(...)`：解析 native symbol，可选 E1 调用，写 E0 observed 事件
  - `java_binding_evidence(...)`：复用 P1-core binding，写 E0 observed 事件
- `tools/check_e4_generalization.py`
  - 18 项本地验收（含 join 强度不得在 loader 未知时升级）
  - 输出 `artifacts/e4-generalization-acceptance.json`
  - 记录本地文件哈希和 Git HEAD，保证报告可复现

## 两个 native 目标

### 目标 1：fixture SO

通过 Java native binding 取得 observed 地址证据：

- class: `dev.nativeengine.fixture.Fixture`
- method: `nativeAdd`
- signature: `(II)I`
- state: `resolved`
- source: `RegisterNatives`
- SO: `libengine_fixture.so`
- path: `/data/user/0/top.niunaijun.blackbox/blackbox/data/app/dev.nativeengine.fixture/lib/libengine_fixture.so`
- offset: `175648`

### 目标 2：Android libc.so

通过 native module/symbol resolve + E1 typed call 取得 observed 证据：

- module: `libc.so`
- path: `/apex/com.android.runtime/lib64/bionic/libc.so`
- instance: `instance-14`
- `getpid` address: `0x7308f09540`, offset `0x93540`
- `getpid()` result: 当前 fixture pid
- `abs` address: `0x7308f53978`, offset `0xdd978`
- `abs(-17)` result: `17`
- `strlen` 被拒绝：`SYMBOL_NOT_FOUND: no defined function export in the selected ELF`

libc path 与 fixture SO path 不同，构成第二个独立 native 模块目标。

## E0 账本约束

E4 写入的事件均为 `observed`：

- `e4_capability_gate`
- `target_module_evidence`
- `target_module_call`
- `target_java_binding`
- `active_call_submitted`
- `active_call_result`
- `call_invalidation`

账本不伪造 `register_natives`。调用释放写成 `call_invalidation` tombstone，而不是删除历史证据。

Join 强度仍按 E1 规则：

- `observed_to_observed`：两端 class/method/signature 与 module path+offset 一致，且 loader identity 双方已知并相等；
- `partial`：地址或方法证据一致，但 loader identity 未知/不等；
- `unknown`：关键主体不一致。

当前 fixture 与 P2-core-b 的 RegisterNatives join 因 `loader_id=unknown` 只能判为 `partial`。E4 不改变这个结论，也不把 unknown loader 升级为完整证据链。

## 验证命令

### E4 验收

```powershell
$py='D:\work\test\frida-c\build-verify-client\Scripts\python.exe'
& $py -m py_compile tools\e4_target_adapter.py tools\check_e4_generalization.py
& $py tools\check_e4_generalization.py --serial 3e6f1443 --output artifacts\e4-generalization-acceptance.json
```

结果：`passed=true`，18/18（最终复跑 pid=`14035`；首次 17/17 pid=`13322` 后补充 join-strength 防升级检查），offset spec=`api33-arm64:jni16/quick24`。

### 本地哈希（来自验收报告）

```text
tools/e4_target_adapter.py        7daf39b2807965d363ac0c816842b88a8ff44866e6318eb67f798330a2974524
tools/check_e4_generalization.py  b11e4412cae7d52920700906a1f308ffbe7cda2f0604f7cb057d9350df0ef9c5
tools/e1_call_kernel.py           bfe42adb51bd7cc0a187d1ddd13f47c93397f25201c9b72f90c549d9cf9ccf86
tools/evidence_ledger.py          a57693ff6ccce2d9db359309d69de1b6cfc8fd5e70ca701733b0459fad4f7b13
native-instrumentation/src/bridge.c fc4091e931489de2be05579d177486f61a1c5ade414190b6450dd5a460eb94b2
```

Git HEAD：

```text
NewBlackbox 0cf61e491e4933951595cb349d6357fa4a55ba76
frida-c     ae706ee4c68635ab20ec0722e186a924a2f4b26f
```

## 回归结果

E4 功能层之后必须跑：

- P18 四变体：plain_unload / native_unload / reload_after / same_method
- P1-core：17 项
- E1：16 项
- E2：24 项
- E3：24 项
- P17：9 组，共 512 项

汇总脚本：`work/verify_e4_reg.py`，输出 `artifacts/e4-reg-summary.json`。

最终回归结果：P18 四变体全 `passed=true`；P1-core 17/17；E1 16/16；E2 24/24；E3 24/24；P17 九组 22/26/101/61/45/158/69/19/11，合计 `TOTAL 512 ALLPASS True`。

## 边界

- E4 证明的是两个不同模块路径上的 observed binding/resolve/call 能力，不证明所有 SO/符号都可调用。
- `strlen` 这类无 defined function export 的符号必须显式拒绝，不能降级为 speculative call。
- E4 不新增 UI；默认输出仍是本地 JSON / Markdown / CLI。
- E4 不把 `loader_id=unknown` 伪装成完整身份链。
- 不提供 hard cancel、crash isolation、完整 debugger 语义。
- 样本、SO、APK、报告不外发；不移动或删除工作区。
