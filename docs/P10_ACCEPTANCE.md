# P10：Java/JNI 主动调用与对象管理验收

2026-11-25，已完成本轮目标。工程 `D:\work\test\NewBlackbox`，分支 `asmzhang`。
未提交、未推送；既有修改保留。Android 复用 P9 宿主，没有新增工具 App 或重建 APK。

## 完成内容

- 在原 TargetSession/统一 CLI 中加入一个按需 Java 服务，复用 GumJS/Java Bridge/ART 反射。
- 真实 ClassLoader 身份、已加载类名快照、分页方法/构造器/JNI 声明、准确描述符与修饰符。
- 显式参数和返回签名的静态/实例/构造调用，正常进入实际注册的 JNI 方法并回调 Java。
- 全部基本类型、64 位 long、Unicode/String/null、基本/引用/嵌套数组与可赋值性检查。
- 128 个对象句柄限额、显式释放、部分结果失败清理、服务停止/reset/断开/重连失效。
- 异常展开、结构化类型/消息/堆栈及截断标记；等待超时保留 request_id，迟到结果单独分流。
- 与其它 Java/Native 观察脚本共存；主动 JNI 调用和 Native Hook 的线程 ID 核对通过。

## 真机结果

小米 23049RAD8C / Android 13 / ARM64 / 4 KiB 页，共 **219 项检查通过**。

| 检查组 | 通过数 |
|---|---:|
| 新 Java/JNI 服务 | 101 |
| 实际统一 CLI 的 Java 入口 | 10 |
| 用户 APK 只读类/方法索引 | 13 |
| 用户 APK 生命周期/自有 probe 兼容回归 | 16 |
| 原统一会话 | 26 |
| 原统一 CLI | 9 |
| SO 实例绑定 | 26 |
| 插桩协议 | 11 |
| 原 RPC 协议 | 7 |

用户 APK 的 24 个选定类解析得到
419 个成员声明，其中 69 个 native 声明。
这包括实际加载的 MMKV 依赖类；不是整个 APK 的所有方法。
只读索引没有主动调用用户业务函数；兼容回归只调用自有 probe SO 并观察生命周期。

自有 fixture 的 `nativeAdd(20,22)` 返回 42，`nativeRoundTrip("真机📱")` 返回 `hello, 真机📱`。
Java→JNI→Java 在实际目标环境中完成。异常、类型错误及超限之后仍能继续合法调用。
大响应失败不丢失服务；缩小页面后可读。部分新增句柄在失败后回收。

短暂 Thread.sleep 的超时验证只证明：PC 停止等待后，原 RPC 可回状态、迟到响应不会串到下一请求，
调用没有被重复提交。它不证明无限阻塞可恢复，也不证明硬取消或崩溃隔离。
本轮没有扩大至全系统调试、寄存器控制或指令级跟踪。

## 运行与源码

新增 `tools/scripts/java-service.js`、`tools/check_java_service.py`、
`tools/check_java_console.py`、`tools/check_target_java_index.py`；
扩展 `tools/engine_session.py`、`tools/engine_console.py`。Android 源码未改。
使用与复现见 JAVA_CALLS.md。Python 编译检查和 JavaScript 语法检查通过。

当前已安装 APK 与 `artifacts/NewBlackbox-P9-arm64-debug.apk` 的 SHA256 一致：
`86e35ba4ee420bb45cf72a9024c3c7e2b17e9887b3d01f7d8101109ba0d16092`。
P9 构建修复继续保留；没有为未变更的宿主做重复构建。

每个测试的 JSON、事件、线程、失败样本、源码摘要、宿主校验和语法结果保存在
`artifacts/p10-summary.json` 及各 `p10-*.json`。本阶段源码快照同时保存原 Git HEAD、
已修改跟踪文件的 diff、新模块源码及构建配置；未包含 build 目录和外部 frida-c 引擎。

## 留存状态与下一优先级

最终目标 PID=24946（仅为本次记录，重新连接前重新发现）。
启动观察为 not_configured，测试控制连接和连接脚本均已释放；Pixel 的 tcp:2199 转发保留。
本阶段不依赖后台任务、云服务或额外设备服务。

1. 调用执行工作单元：异步请求/结果、明确运行/阻塞状态、可恢复清理；继续沿用当前 API 和队列。
2. JNI 关联：捕获 RegisterNatives，衔接声明、实际地址和具体 SO 实例，覆盖重注册及卸载寿命。
3. 纯 SO 分析工作进程与环境配置；独立进程隔离适用于自己的 SO 工作单元，不能直接搬走真实目标 jobject。
4. Trace 深化与调试后端，之后再增加完整 GUI。

当前调用仍占用 GumJS 调度线程，native 崩溃仍会影响目标进程；反射也受类加载/权限/线程语义约束。
这些边界已写入使用说明和 describe，不作为已完成能力对外宣称。
