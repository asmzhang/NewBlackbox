# 容器内统一插桩首版

2026-11-24，在小米 23049RAD8C / Android 13 / ARM64 上完成自有测试 APK 的容器内闭环。
宿主分支为 `asmzhang`；本轮未提交、未推送。

## 实现

```text
PC EngineClient
  └─ adb forward → 原有 Unix socket / EngineControl
      ├─ 原有 NativeSession：动态 ABI 调用
      └─ InstrumentationSession：每个连接拥有自己的脚本与事件队列
          └─ libengine_instrumentation.so
              └─ frida-c / Gum + GumJS / QuickJS
                  ├─ Java Bridge：Java Hook
                  ├─ Interceptor：Native Hook
                  └─ Stalker：基本块 Trace
```

JNI 适配层位于 `native-instrumentation/`。直接编译兄弟目录 `../frida-c/subprojects/frida-gum`，
不复制引擎源码、不启动 Frida Server、不依赖 Gadget listen 或第二条设备通信通道。
frida-c 基线为 `cf1ffd683cd562e945c470a2e0173ebc29bdedb2` / Frida 16.7.19；SDK 使用 `official`。
构建仍自动包含仓内可用的 V8 支持，运行时明确选择 QuickJS；尚未进行体积裁剪。

Gum 在进程中初始化一次，拥有独立 GMainContext 工作循环。会话关闭时同步卸载其脚本和
释放队列，进程内运行时保留供下一次连接使用。脚本通过 JNI 全局引用绑定实际目标 ClassLoader，
不依赖宿主默认 ClassLoader。

新增 `-Instrumentation` 构建选项默认关闭；控制通道仍要求 Debug 构建和 `-Control`，
并仅接受 Unix socket 的 adb-shell/root 对端。基线 APK 已重新构建并确认没有 engine 共享库。

## 接口

沿用 JSON-RPC 2.0 请求与连接 `session_id`、目标 `context_epoch`。仅在 Application.onCreate
完成后接受有状态请求。现阶段脚本源码由 PC 显式传入。

| 方法 | 参数 | 返回 |
|---|---|---|
| `script.load` | `source`、可选 `name` | `script_id`、QJS、版本 |
| `script.post` | `script_id`、对象 `message`、可选 `data_base64` | `posted` |
| `script.unload` | `script_id` | `unloaded` |
| `events.poll` | 可选 `max_events`（默认 8，范围 1..16） | `events`、`dropped_total`、`remaining` |
| `session.reset` | 连接会话 | 卸载所有脚本并释放 NativeSession 资源 |

事件含会话内递增的 `sequence`、`script_id`、单调时间 `monotonic_us`、GumJS 原始对象
`message`，有二进制时附 `data_base64`。Java/Native/Trace 的脚本消息共用该队列与原控制通道。
UTF-8 和非 BMP 字符通过 byte[] 跨 JNI，已验证中文和手机 emoji。

队列最多 1024 条、序列化数据共 2 MiB；满时丢最旧事件并累计丢弃数。单条原始消息最多
32 KiB、二进制最多 16 KiB，每个会话最多 16 个脚本，脚本源码最多 48 KiB UTF-8。
事件读取会消费队列，暂不提供确认或重放。PC 断开或读超时关闭连接时会卸载全部脚本。

## 构建与验证

需要已有 Android SDK、NDK r25c、CMake 3.31.6、Ninja、Node，以及 Frida 构建使用的 llvm-mingw。
宿主和现有 NativeSession 保持 NDK r28c；Gum JNI 适配库独立使用已验证的 r25c。

```powershell
python tools/build.py --target engine --probe --control --instrumentation --offline
python tools/build.py --target fixture --offline
```

可用 `-FridaRoot` 指定 frida-c 目录。当前仅提供 ARM64 插桩库，请使用 ARM64 宿主 APK。
先安装宿主，再把 `engine-fixture-debug.apk` 导入 BlackBox、从容器列表启动。测试应用的
Activity 每 500ms 从 Java 主线程调用自有方法和 SO，并把结果写入自己的私有目录。
这个循环属于验证 fixture，不属于目标运行时。

```powershell
# PID 从本次目标的 nativeengine-runtime-probe.json 获取，重启后重新读取。
python tools/check_instrumentation.py --serial 3e6f1443 --pid TARGET_PID --output artifacts/p3-xiaomi-container.json
python tools/check_instrumentation_protocol.py --serial 3e6f1443 --pid TARGET_PID --output artifacts/p3-instrumentation-protocol.json
python tools/check_rpc.py --serial 3e6f1443 --pid TARGET_PID --output artifacts/p3-protocol-regression.json
```

已保存启用插桩的宿主到 `artifacts/NewBlackbox-P3-arm64-debug.apk`。默认基线构建会覆盖
`app/build/outputs/apk` 的常规输出，不会覆盖该已验证产物。

## 本次结果

容器内测试进程 PID=17752，GumJS 报告 PID 与生命周期记录一致，目标 ClassLoader 一致。

- Java 方法返回值：42 → 1337。
- Native 方法返回值：42 → 142。
- 实际应用主线程执行循环计算仍为 45，Stalker 记录到 73 个目标 SO 基本块事件。
- PC→脚本→PC 的 nonce、`01 02 03 04` 二进制及中文/emoji 回传通过。
- 卸载脚本后及 PC 断开后，Java/Native 均恢复 42，计算仍为 45。
- 核心闭环 12 项检查通过；新接口编译错误、非法句柄、源码限制、队列压力等 11 项检查通过。
- 1201 条突发事件保留最新 1024 条、记录丢弃 177 条，顺序与总数核对通过。
- 原有 Native 调用与 7 项线协议检查通过。
- RPC 线程在显式目标调用区间可收到 Native Hook，返回值 142，回调事件已确认。
- 默认基线 APK 构建通过，APK 中无 `libengine_*` 共享库。

## 实现中处理的关键问题与边界

1. Frida 的 GLib 要由 Gum 显式初始化。适配层先使用系统 `pthread_once` 初始化 Gum，再使用
   GLib；不能在初始化前先调用 `g_once_init_enter`。
2. Gum/GLib 可能把接触它的 RPC 线程标记为内部线程。显式目标 Native 调用临时解除一次
   Interceptor 忽略状态，并在 finally 中恢复；对应 Native Hook 已实测。
3. 同一路径 SO 在容器的不同链接器命名空间可能有多份映射。新 `module.load` 不保证取得
   应用已使用的同一个实例。本次 Trace 直接跟踪实际 Java→Native 调用，避免把重新 dlopen 的
   副本误当成应用执行证据。现已增加独立的已加载实例绑定接口，见
   [INSTANCE_BINDING.md](INSTANCE_BINDING.md)；旧 `module.load` 的语义保持不变。
4. 测试 Trace 在执行前通过 `Stalker.exclude` 排除非目标模块；仅过滤输出不足以控制跟踪范围。
   未排除容器/JNI/引擎路径的测试出现过停滞。当前通过的是明确限定目标 SO 的基本块 Trace。
5. 任意脚本可以阻塞或崩溃进程；同步加载/卸载不提供硬取消。能力仍在用户态，未实现整机暂停、
   通用断点调试、完整访存记录、确定性重放或任意 Android/ABI 兼容。

启动阶段自然业务调用观察现已完成，详见 [STARTUP_OBSERVATION.md](STARTUP_OBSERVATION.md)。
它使用同一 Gum 运行时和控制通道，新增进程级脚本所有者与独立队列。

自有 APK 的闭环已完成。随后已在用户提供的记事本 APK 上通过冷启动兼容性验证：目标
ClassLoader、真实 Activity 生命周期 Hook、SO 延迟加载观察、探针 Hook/Trace 与回传均通过。
见 [TARGET_COMPATIBILITY.md](TARGET_COMPATIBILITY.md)。目标业务自然调用已经捕获；
libn.so JNI 自然调用的限定基本块 Trace 现已完成，见 [SCOPED_TRACE.md](SCOPED_TRACE.md)。
主动业务调用 ABI、完整指令日志与长期稳定性仍待后续验证。
