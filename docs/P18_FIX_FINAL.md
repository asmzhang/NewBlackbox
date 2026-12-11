# P18 最终修复固化（Java Hook 生命周期 / 进程级共享 Java Bridge owner）

> **状态：历史（2026-12-11 退役）**。本文描述的 owner/client 补丁已从仓库移除，`frida-java-bridge`
> 回到 npm 6.3.9 原样。原因：同一套崩溃在**官方 16.7.19 server** 上完整复现——上游本来就
> 不支持"一个方法被多个脚本替换"，补丁只是把失败模式换成另一种。现行结论、实测证据与 xfail
> 口径见 [`UPSTREAM_MULTI_SCRIPT_LIMIT.md`](UPSTREAM_MULTI_SCRIPT_LIMIT.md)；构建契约见
> [`DEPENDENCIES.md`](DEPENDENCIES.md)。本文件保留作根因与术语考古。

> 本地固化文档，不提交任何仓库（新仓库 frida-c 与 NewBlackbox 均为他人/本地工作树）。
> 日期：2026-11-26。设备：3e6f1443（Redmi marble，Android 13 / API 33 / arm64）。

> **状态横幅（2026-11-28 审计后更新）**：第 3 节"手动同步 android.js + 删生成物"的做法**已过时**——最终依赖治理（见 docs/DEPENDENCIES.md 与 deps.lock）把构建链改为自动再生：generate-runtime.py 每次生成前镜像 vendored node_modules，CMake custom command 的 DEPENDS 已包含 deps 里的 android.js/objc/swift JS。现在修改 deps/android.js 后**直接跑 tools/build.py 即可**，nb doctor 会校验 source/generated sha256 一致性。本文件其余内容（根因、术语、验证数据）仍有效。

## 0. 术语表（audit ★6：三层各一套名词，先统一）

| 术语 | 定义位置 | 含义 |
|---|---|---|
| carrier / jbs | bridge.c `EngineJavaBridgeCarrier`、android.js `engineJbs` | **同一物**：libengine_instrumentation.so 内 64 字节进程级共享状态 + 12 个函数槽（jbs = Java Bridge State，审计后统一叫 carrier） |
| keeper | bridge.c `load_java_bridge_keeper()` 创建的永驻 qjs 脚本 | 唯一 owner realm；进程生命周期持有、永不 unload、不进 session->scripts |
| owner | android.js `engineResolveRole()` → 'owner' | 持有 CModule 与 ART 补丁的 realm（= keeper） |
| client | `engineResolveRole()` → 'client' | 共享 owner 的表/函数地址、从不写机器码的用户脚本 realm |
| standalone | `engineResolveRole()` → 'standalone' | 无 carrier 时走上游原版行为（PC 侧 frida 注入场景） |
| failed | `engineFailSharedBootstrap()` | owner bootstrap 失败；后续共享请求 fail-fast |
| slot 10 / delete-if-owner | android.js `ENGINE_FN_DELETE_IF_OWNER_ATOMIC` | 原子 compare-and-delete；client 的 revert 只走这一条 |
| slot 11 | 预留，必须为 NULL | 读到非空 = native 与 JS runtime 脱钩（deps.lock sha256 可定位） |

## 1. 问题与根因（第一性原理）

- ART quick entrypoints（`art_quick_generic_jni_trampoline` / `art_quick_to_interpreter_bridge` / `art_quick_resolution_trampoline`）是**进程唯一一份机器码**，Java hook 靠原地 patch 前 8/16 字节。
- 每个 GumScript 是**独立 JS realm**，自带 frida-java-bridge 状态：`artQuickInterceptors[]`、`taughtArt*`、`patchedClasses`、`inlineHooks`、CModule 的 `lock/methods/replacements`、以及每个 interceptor 的 `overwrittenPrologue`。`Memory.alloc` 也是 realm 资源，随 realm 销毁释放。
- 结果：脚本 A 的 activate 保存真原字节；脚本 B 的 activate 在 A 的 stub 上打补丁并保存 A 的 stub 当“原字节”。卸载 A 时把真原字节写回 → B 的 hook 失效；卸载 B 时把 stub 头写回但 +8 target slot 是真原字节 → BR 到野地址 → SIGBUS BUS_ADRALN `0x000317e46d020fe2`。
- 上游 frida-java-bridge 本来就承认多脚本限制（android.js 注释：“Already replaced by another script. For now we don't support replacing methods from multiple scripts…”）。

## 2. 最终方案（代码层面）

**进程级唯一 owner + 永不卸载 keeper realm；client 共享替换表但不写机器码；原子 compare-delete。**

- `bridge.c`：
  - 新增 native carrier `engine_jbs_data / engine_jbs_claim / engine_jbs_publish / engine_jbs_fns / engine_jbs_fail`（`exports.map` 导出）。64 字节 native `g_malloc0`（不进 QuickJS native resource，realm 销毁不会释放）。状态机 `PENDING(0)/READY(1)/FAILED(2)`；`engine_jbs_fns()` 有界等待（~10s）后返回 NULL。
  - 新增 `load_java_bridge_keeper()`：在 `backend = gum_script_backend_obtain_qjs()` 后、Gadget listen 前同步创建 qjs keeper `globalThis.__ENGINE_KEEPER__ = true; Java.perform(...)`，永久持有引用，不进 session->scripts、不卸载。keeper 脚本消息走 `keeper_on_message` → `g_warning("P18 keeper: ...")` 暴露诊断。
- `frida-java-bridge/lib/android.js`：
  - `engineGetJbs()` 通过 libc `dlsym(RTLD_DEFAULT, name)` 找 carrier（**关键陷阱**：libengine_instrumentation.so 自 cloak，`Process.enumerateModules()`/`Module.findExportByName` 找不到它）。
  - keeper claim 成功 → owner；其余 realm → client。owner 在 `_getApi()` 末尾（VM 就绪后）执行 ensure* bootstrap + `enginePublishOwnerFns()`，发布 CModule 的原始函数地址（`cm.*`）到 carrier。
  - owner 的 `lock/methods/replacements/last_seen_art_method` 使用 native carrier data；CModule 代码页随 keeper 永存。
  - client `makeArtController` 直接返回共享地址包装的 `replacedMethods/hooks`，跳过 CModule 创建、ensure* 补丁、ArtQuickCodeInterceptor.activate；`revertGlobalPatches()` 对 shared 模式只清 realm 集合不写机器码。
  - client `ArtMethodMangler.revert()` 只在 `delete_replacement_method_if_owner(hookedMethodId, replacementMethodId)` 原子删除成功后恢复自己的 ArtMethod 元数据；不恢复共享 entrypoint 机器码。
  - 新增 CModule 函数 `delete_replacement_method_if_owner(original, expected)`，避免 get→delete 竞态误删后脚本 hook。

### 隐蔽 bug 记录

- keeper `vm` 作用域错误：`const vm = new VM(temporaryApi)` 在 `if(isArt){}` 块内，owner bootstrap 引用块外不可见 → `'vm' is not defined` → status=FAILED。已用 `let engineOwnerVm` 提到 `_getApi()` 作用域修复。
- `gum_script_load_sync(GumScript*, GCancellable*)` 不接 GError；错误由 carrier 状态机检测。
- `NativeFunction` 参数不支持 `'string'`：符号名用 `Memory.allocUtf8String()` 传 pointer。
- 构建生成链陷阱：`generate-runtime.py:130-134` 只在 `.bin/frida-compile` 不存在才 copytree；`CMakeLists.txt:201-224` DEPENDS 不含 deps 里的 `android.js`。必须手动同步 + 删生成物（见下）。

## 3. 构建命令（必须 -Probe -Control）

```powershell
# 0) 每次改 deps/android.js 后必须：Copy-Item 到生成树 + 删旧生成物
$src='D:\work\test\frida-c\deps\npm-gumjs-runtime\node_modules\frida-java-bridge\lib\android.js'
$dst='D:\work\test\NewBlackbox\artifacts\instrumentation-standard-arm64\_engine\bindings\gumjs\runtime-priv\node_modules\frida-java-bridge\lib\android.js'
Copy-Item -LiteralPath $src -Destination $dst -Force
Remove-Item -LiteralPath 'D:\work\test\NewBlackbox\artifacts\instrumentation-standard-arm64\_engine\bindings\gumjs\gumquickscript-java.h' -Force
Remove-Item -LiteralPath 'D:\work\test\NewBlackbox\artifacts\instrumentation-standard-arm64\_engine\bindings\gumjs\runtime-priv\out-qjs\java.js','...\java.qjs' -Force -ErrorAction SilentlyContinue

# 1) 构建（$env:ANDROID_HOME 空，必须显式 -SdkRoot；脚本未签名需进程级 Bypass）
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
python tools/build.py --instrumentation --standard-gadget --probe --control --target engine --sdk-root "$ANDROID_HOME"

# 2) 安装（多设备必须 -s）
& 'D:\platform\Android\Sdk\platform-tools\adb.exe' -s 3e6f1443 install -r 'D:\work\test\NewBlackbox\app\build\outputs\apk\debug\BlackBox_4.0.0_arm64-v8a-debug.apk'
```

- 产物：`artifacts\instrumentation-jni\arm64-v8a\libengine_instrumentation.so`（107,217,216 B）、`app\build\outputs\apk\debug\BlackBox_4.0.0_arm64-v8a-debug.apk`（64,919,621 B）。
- 不带 `-Probe -Control` 的 APK 不会写 `nativeengine-runtime-probe.json`，fixture_control 会报 "Fresh fixture did not initialize"。
- `2>&1 | Select-String` 会把 CMake Deprecation Warning 变 NativeCommandError，构建确认要直接看 BUILD SUCCESSFUL。

## 4. 验证结果（2026-11-26）

### P18 四变体（系统 python，frida 16.5.7）

| 变体 | 报告 | 结果 |
|---|---|---|
| plain_unload | artifacts/p18-ctl-plain_unload.json | passed=true |
| native_unload | artifacts/p18-ctl-native_unload.json | passed=true |
| reload_after | artifacts/p18-ctl-reload_after.json | passed=true，before {52,'hello, test-B'} → after_first {42,'hello, test-B'} → after_reload {52,'hello, test'} |
| same_method | artifacts/p18-ctl-same_method.json | passed=true，after {142,'hello, test'}（Fixture.javaValue(41)=42，+100 后 142） |

入口点字节证据（p18-ctl-reload_after.json）：baseline / first_hook / second_hook / first_unloaded 三个阶段三个 entrypoint 前 8 字节全是同一 owner stub `50000058 00021FD6`，无 per-realm patch/restore 抖动。

### P17 回归（隔离 venv `D:\work\test\frida-c\build-verify-client\Scripts\python.exe`，frida 16.7.19）

9 组共 512/512 全通过：handover 22 / engine_session 26 / java_service 101 / protocol 11 / resident_scripts 61 / resident_native 45 / resident_trace 158 / async_calls 69 / phone_scripts 19。报告 `artifacts\p18-reg-*.json`，`ALLPASS True`。

## 5. 边界与遗留

- P18 owner 常驻：一个进程一个 keeper realm，不卸载；hook removal 未实现为“回到未 hook 状态”（卸载脚本只清自身映射，最后 set 生效）。
- P9–P18 全部改动未 commit（用户要求不 commit 他人仓库）；frida-c 分支 main HEAD cf1ffd68 也有改动。
- 历史谜题：谁删过 `work/p18_probe.py`、`work/p18-reference/android-upstream.js`、`outputs/`（现 p18_probe.py 又可见，未查）。
