# frida-c 与我们的统一插桩方案

检查日期：2026-11-24。源码位置：`D:\work\test\frida-c`。

检查基线：`main`，提交 `cf1ffd683cd562e945c470a2e0173ebc29bdedb2`。
本文已更新到本地构建及小米真机复测结果；构建/依赖治理现状（单源再生、deps.lock、nb doctor）见 [DEPENDENCIES.md](DEPENDENCIES.md)。

获取结果：浅克隆，完整工作树共 62,359 个受跟踪文件，缺失 Git 对象为 0，工作树干净。CMake 能解析四个 Android preset；这项检查不代表 Android 产物已构建成功。

## 结论

适合作为我们统一插桩引擎的候选。它把 Frida 16.7.19 的 Gum、GumJS 和部分 Core 构建接到了 CMake，带有离线依赖。Java Hook、Native Hook、Trace 可以采用同一 Frida 技术栈。

建议采用进程内嵌入方式：NewBlackbox 承载目标应用，我们的控制层管理会话，Gum/GumJS 提供插桩。ARM64 最小闭环已在独立测试 APK 上通过，正式接入仍待实施。

它仍是用户态插桩引擎，不能由此推导出整机暂停、内核调试、完整内存访问记录或确定性重放能力。

## 四项能力的对应关系

| 我们需要的能力 | 仓库中的实现 | 尚需我们完成的部分 |
|---|---|---|
| Java 函数 Hook | GumJS 中的 `frida-java-bridge`，仓内版本 6.3.9 | 目标 ClassLoader、安装时机、Hook 句柄及清理 |
| Native 函数 Hook | Gum Interceptor；GumJS 的 Interceptor 绑定参与构建 | 统一请求接口、模块与符号定位、生命周期管理 |
| Trace | Gum Stalker；含 follow/unfollow、transformer、callout 接口 | 线程与地址范围过滤、输出格式、批处理及停止清理 |
| 事件回传 | `gum_script_set_message_handler()` 接收消息和 `GBytes`；`gum_script_post()` 向脚本投递消息 | 与现有 PC 通道对接、事件编号、缓存上限、背压及丢弃计数 |

这里的“统一”是共同依托 Gum/GumJS 运行时与会话层。Java Bridge 本身依赖 JavaScript，单独拿 Gum C 不能获得 Java Hook。

Stalker 的执行事件与 transformer 提供了扩展基础；完整记录每次访存仍需要专门实现并验证。

## 源码中确认的要点

- `CMakeLists.txt:18`：工程版本为 **16.7.19**。
- `CMakePresets.json`：产品 preset 指定 `GUM_SDK_VARIANT=official`。
- `subprojects/frida-gum/bindings/gumjs/CMakeLists.txt:226`：存在静态库及 `Frida::GumJS` alias，可供嵌入链接。
- 同一构建清单包含 `gumquickinterceptor.c`、`gumquickstalker.c`，并生成 Java Bridge 运行时头文件。
- `subprojects/frida-gum/bindings/gumjs/gumscript.h:61`：脚本消息回调；`:64`：脚本消息投递。
- `subprojects/frida-gum/gum/gumstalker.h:181`：按线程 follow；`:232`：插入 callout。
- `subprojects/frida-gum/cmake/gumjs-host.c`：现成的 JNI 嵌入示例，会初始化 Gum、创建 QuickJS 脚本并安装消息回调。

## 对我们有影响的边界

1. **不是纯 C 的全新实现。** Gum/Core 沿用 Frida，Core 有 Vala 生成的 C；部分 SDK 和 agent 以预编译形式入仓。只换了构建体系，不等于全部依赖都能在本仓从源码重建。
2. **不要照搬历史 host。** `docs/engine/`、`docs/android-slice/` 已标为历史归档。现存 `gumjs-host.c` 是单实例冒烟示例：消息主要写 logcat，忽略二进制 `GBytes`，还有等待 Java 就绪的测试逻辑。应复用其底层接口，另写薄适配层。
3. **SDK 选择影响运行。** 根 README 记载：Java Hook 曾因链接 `src` SDK 异常，换为 `official` 后通过。独立构建 Gum 时，其默认值仍可能是 `src`，必须显式指定。该运行结论来自仓库记录。
4. **历史 Gadget 连接失败没有在本轮正确配置的测试中复现。** 自编及官方同版本 Gadget 均已在小米通过 listen attach、RPC、双向和二进制消息。不能继续将历史记录当作当前必然缺陷；我们自己的控制通道仍待接入。
5. **QuickJS 运行不等于已裁掉 V8。** `GumSdk.cmake` 会自动检测并链接仓内 V8。若要最小体积，需要补明确的构建选择，不能仅在运行时选择 QJS 就宣称裁剪完成。
6. **当前 NewBlackbox 仍有 Dobby 调用。** 本轮没有修改它们。若以后要求整个目标进程仅使用一种 Native Hook 机制，还需单独迁移并验证容器内部 Hook。
7. **首次构建 Gadget 的目标开关已修复。** 原脚本只选择构建目标，默认关闭的 Gadget 不会启用。现在请求 `--target frida-gadget` 会自动传 `-DFRIDA_C_GADGET=ON`，已通过关闭后再启用的构建验证及 CLI 回归测试。

## 建议的第一步

我们自己的 fixture 已验证同一个进程、同一套 GumJS 运行时中的 Java 方法改返回值、Native 方法改返回值、Native 调用期间的 Stalker 基本块事件与 PC 回传。listen 模式还验证了脚本卸载后 Hook 恢复。

第一轮优先复现仓库已有的 official SDK 构建行为。通过后，再进行构建裁剪与 NewBlackbox 生命周期接入。最终目标是一个插桩运行时、一套会话管理、一套事件协议。

ARM64 Server/Helper/Gadget 已编译，自编 Gadget 在小米 Android 13 测试 APK 中运行通过；尚未接入 NewBlackbox。Server 仅验证版本入口，未验证其注入/spawn/gating。
