# 项目交付形态：一个 Android 宿主，一套内置引擎

> 状态横幅（2026-11-28）：本文写于 P17 时代，交付形态的现行权威是 [STABLE_ENGINE_SURFACE.md](STABLE_ENGINE_SURFACE.md)（F0 nb.py 命令契约）与 [PANORAMA.md](PANORAMA.md)；本文保留供考古。

本项目的 Android 工具主体是现有 NewBlackbox APK。
Java Hook、Native Hook、Trace、原生调用和事件回传应作为它的内置能力，
由手机独立使用，PC 可选接管同一个目标会话。

## 当前工程中的组件

| 组件 | 打包形态 | 用途 |
|---|---|---|
| app / NewBlackbox | Android 工具 APK | 唯一宿主入口，承载容器和引擎 |
| Bcore | 内置库 | 目标应用、进程、组件及环境管理 |
| engine-core | Android library / AAR | JNI、上下文、生命周期、控制协议与会话 |
| native-engine | 内置共享库 | 原生加载、ABI 调用、缓冲区和资源管理 |
| native-instrumentation | 内置共享库 | 同一 Gum/GumJS/QuickJS 的 Java/Native Hook 与 Stalker |
| 用户提供的 APK | 被分析目标 | 提供真实的应用、ART/ClassLoader 和 SO 环境 |
| engine-fixture | 开发测试 APK | 验证已知 ABI、结果、实例选择和清理，不承担工具功能 |
| tools/check_* | PC 验证脚本 | 开发验收；当前部分脚本固定了样本包名 |
| tools/engine_client.py | 通用 PC 客户端 | 对所选 serial/PID 使用同一 JSON-RPC 会话 |

app 依赖 engine-core，不依赖 engine-fixture。Hook 和 Trace 也没有各自的 Android APK。
P7/P8 的新能力通过现有宿主接收脚本，复用 P6 已安装的 APK。
P9 更新同一个宿主 APK，修复共享 JNI 线程寿命，并增加通用命令行入口；没有新增 Android 工具 App。
P10 复用该 APK，在同一通道内通过按需 Java 服务补齐方法索引、调用及对象管理。
P12 采用与 JNI 适配共用 GumJS 的 Gadget 标准接入，加入宿主内的最小“分析会话”页。
手机先启动任务、PC 接管、PC 断连后手机继续并停止的真实操作已验收，见 P12_HANDOVER.md。
P13 复用现有线程池补齐 Java/Native 异步调用边界，Native 调用已接入驻留核心，见 P13_ASYNC_CALLS.md。
实际阻塞、取消、断开、对象和 SO 寿命均有真机结果；调用编辑页仍待实现。
P14 将 Native 观察加入同一手机页面和驻留核心，与 Java 观察可以同时运行。
手机选择实际 SO 实例和导出符号，PC 接管原任务，断开后仍继续；详见 P14_NATIVE_OBSERVER.md。
P15 将既有单次/单线程/实际映射的基本块 Trace 接入同一任务路径，手机可配置与预览样本，PC 可分页读取结果；详见 P15_RESIDENT_TRACE.md。
P16 默认使用直接 Frida JS：同一页面编辑/导入、加载/卸载和读取日志，调用和 Hook/Trace 均写在 JS 中。
旧表单作为观察预设保留，不扩展专用函数调用表单；见 P16_JS_WORKSPACE.md。
P17 收敛现有实现：SO 绑定和脚本日志只在所属任务保留，旧 Java 服务按需加载；手机日志按保留窗口刷新，见 P17_CODE_CLEANUP.md。

## 已有能力与尚未完成的产品入口

现有链路：

```text
PC EngineClient（命令行 / API）
    ↓ 原有 adb 转发和 Unix socket
NewBlackbox 宿主内的目标进程
    ├─ 实际应用环境与 ClassLoader
    ├─ 原生调用、已加载 SO 实例绑定
    └─ Gum/GumJS/QuickJS
         ├─ Java Hook
         ├─ Java/JNI 声明索引、显式主动调用、对象与异常
         ├─ Native Hook
         ├─ 限定基本块 Trace
         └─ 有界事件回传
```

当前已有统一的底层协议和脚本运行时；P9 增加了共用 TargetSession 的统一命令行首版，
将目标选择、Hook/Trace 任务、事件与清理接入同一入口，见 [UNIFIED_CONSOLE.md](UNIFIED_CONSOLE.md)。
完整的图形工作台尚未实现。
因此，“验证脚本已通过”不等于“统一工具产品已经完成”。

最终操作应收口为：

1. 选择设备和目标进程，建立一个目标会话。
2. 在同一会话里查看 Java 类、SO 实例、符号与 JNI 对应关系。
3. 创建 Java Hook / Native Hook / Trace 任务，使用一致的启动、停止和资源释放方式。
4. 在同一事件视图关联线程、SO 实例、函数偏移、调用与 Trace。
5. 明确显示运行、被冻结、断开及上下文变化等状态。

本轮首先补了通用客户端的 TARGET_FROZEN 诊断：发现目标主线程停在 do_freezer_trap 时，
连接前立即报告被冻结，避免将这个状态混同为普通控制通道超时。

## 下一优先级

最小会话/任务 API 与命令行一起推进，完整 GUI 后移。Java/JNI 调用与受管理对象首段已完成；
调用执行、驻留 Native 观察/Trace 和直接 JS 入口已完成，接下来围绕 JS 稳定与兼容继续推进，
再补 JNI 声明到实际函数地址的关联与纯 SO 环境。
全景及调整后的清单见 [PANORAMA.md](PANORAMA.md)。
验证程序保留为内部回归目标。界面与 API 应使用目标选择和通用配置，
减少用户需要直接操作样本专用脚本的情况。

当前已经验证原 APK 进程中的 SO 原生执行。更通用的纯 SO 会话、
JNI 注册地址关联、调用硬取消/崩溃隔离、通用调试器控制、内核或 EL2 后端仍未完成。
