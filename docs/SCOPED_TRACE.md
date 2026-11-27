# 自然 Native 调用的限定基本块 Trace

后续 P8 已完成主要范围归因并将范围外事件从 122 降到 22，目标代码执行期间为 0；
见 [TRACE_RANGE.md](TRACE_RANGE.md)。本文件保留 P7 阶段结果。

2026-11-24，asmzhang 分支。P7 复用已安装的 P6 宿主和同一 Gum/GumJS/QuickJS 运行时，
新增 PC 配方与脚本侧 Trace，不需要新的 APK 或通信服务。本轮未提交或推送。

## 目标 APK 的结果

在小米 23049RAD8C / Android 13 / ARM64 上，对目标自然执行的
libn.so:Java_com_bytedance_ad_common_interal_Nano_n 跟踪一次。

- 记录到 78 个目标基本块事件。计数包含重复执行，样本最多保留 64 条。
- 函数自然返回，停止后完成 Stalker 垃圾回收，启动观察窗口随后自动卸载。
- 所有样本均在实际执行的 libn.so 映射内，记录基址和模块内偏移。
- 只跟进入该函数的一个线程；没有主动调用目标函数，也没有读取或修改其参数和返回数据。
- 多次冷启动的目标块计数相同，首次验证约 1.323 ms，后续验证约 1.287 ms。
- 启动观察与普通 Java 脚本共存、事件队列隔离和显式清理继续通过。

准确的最终 PID、时序、样本与检查结果以 artifacts/p7-startup-trace.json 为准。

## 核心实现

复用 Interceptor 的进入/退出边界和 Stalker 的原生 onEvent 回调。
Gum 自带 CModule 编译 scoped-trace-sink.c；热路径中的计数、时间检查与有界样本写入在 C 中完成。
每个普通块不进入 JavaScript，也不向 PC 发一条消息。

EngineScopedNativeTrace 在函数第一次真正进入时选择该次调用所属的 SO 映射，
然后按实际基址配置采集器。其它已加载模块与可见的范围外可执行映射会被排除；
跟踪期间观察到的新模块也会加入排除范围。
同一路径 SO 的其它映射不会因为更早被枚举就抢占本次 Trace。

采集器仅输出目标映射内的块地址/偏移。范围外事件另行计数并受 128 次上限保护。
本次目标调用确实观测到 122 个范围外块事件，未逐一归因；
因此当前结果是按目标映射筛选的有界块记录，不能据此宣称底层没有经过范围外块。

| 限额 | 当前范围/行为 |
|---|---|
| 调用 | 每个 Trace 对象最多一次，停止后不重新触发 |
| 线程 | 进入指定函数的当前线程 |
| 目标块 | max_blocks=1..8192；达到上限时 C 端立即停止采集 |
| 范围外块 | 128；达到上限以 range_budget 停止 |
| 输出样本 | max_samples=1..128；固定容量，满后仅计数 |
| 时长 | max_ms=1..500；原生单调时间检查与 JS 定时器共同停止跟踪 |
| 状态内存 | 独立 4096 字节分配，先校验 C 结构大小 |

停止原因包括 return、block_budget、time_budget、range_budget、manual、window 和 module_removed。
停止后不会重新触发。函数进入前也可取消；原函数仍按应用逻辑继续执行。

## 停止与清理

初版在原生事件回调里同步请求 Stalker 清理，触发过自有 fixture 进程崩溃。
最终版先由 C 端停止采集，再通过 setImmediate 排队请求 unfollow，等回调退出后清理。
返回、超时和手动停止路径也共用同一停止逻辑。

采集上限与完全退出跟踪存在一个协作式清理间隔：

- target_blocks/outside_blocks 是停止采集前的受限计数。
- delivered_events 是到生成停止摘要时收到的原生块事件数，可能含停止采集后的尾部事件。
- stopped_monotonic_us 表示停止采集时间；
  after_unfollow_request_monotonic_us 表示发出 unfollow 请求之后的时间。
- scoped-trace-cleaned 表示 Stalker.garbageCollect 已返回无待回收内容。
  自有测试还在原函数再次执行后确认原生事件计数不再增长。

max_ms 受线程调度和 JS 运行时可用性影响；它不取消或强制返回目标函数。
同时在同一线程上启动多个独立 Stalker 跟踪尚未作为支持场景验证。

## 自有 fixture 验证

使用同一份 EngineScopedNativeTrace 与 C 采集器，跟踪真实应用主线程上的 fixture_trace(10)。
额外加载同路径的另一份映射，先把该副本交给模块观察，再验证实际 JNI 使用的映射被选中。

| 路径 | 验证内容 |
|---|---|
| 正常返回 | 73 个目标块事件，结果仍为 45 |
| 块数上限 | 目标块到 3 次即停止采集，只保留 2 个样本；函数随后仍返回 45 |
| 超时 | 在自有 fixture 的外部等待期间停止 Trace，约 5 ms 限额；函数仍返回 45 |
| 手动停止 | 函数处于外部等待时由 PC 请求停止；函数仍返回 45 |
| 进入前取消 | 不产生 Trace，后续自有函数仍正常执行 |

正常返回、块限额、超时和手动停止均验证：一次调用、一个线程、实际实例地址、
样本边界、清理完成、清理后事件安静、返回值 45 与未受影响的 nativeAdd=42。
当前自有 fixture 共 82 项检查通过。

目标 Trace、启动观察回归、目标 Java/Native 兼容、统一插桩、实例绑定与 RPC 回归结果
分别保存在 artifacts/p7-*.json。默认未选择 Trace 时，原启动观察仍工作。

| 本轮结果 | 通过项数 |
|---|---:|
| 目标自然调用 Trace、启动时序、共存与清理 | 34 |
| 自有 fixture 五条停止路径与实际实例选择 | 82 |
| 原启动观察回归 | 19 |
| 目标 APK Java/Native 兼容回归 | 16 |
| 原统一插桩回归 | 12 |
| SO 实例绑定回归 | 26 |
| RPC 回归 | 7 |
| 合计 | 196 |

测试后已删除两份启动配置，并冷启动记事本确认 startup.describe=not_configured。
Pixel 6 的 tcp:2199 转发保留。

## 复现与文件

已有可用宿主和已导入的测试 APK 时：

```powershell
python tools/check_scoped_trace.py --serial 3e6f1443 --output artifacts/p7-scoped-fixture.json
python tools/check_startup_observation.py --serial 3e6f1443 --trace-module libn.so --trace-symbol Java_com_bytedance_ad_common_interal_Nano_n --trace-max-blocks 2048 --trace-max-samples 64 --trace-max-ms 100 --output artifacts/p7-startup-trace.json
```

第二条命令只观察目标冷启动中的自然调用，复用原 startup 配置和 RPC。
工具结束会 dispose 并删除自己的配置；已有配置文件会被保留并报错。

| 文件 | 用途 |
|---|---|
| tools/scripts/scoped-trace-sink.c | Gum 原生事件采集、限额和时间 |
| tools/scripts/scoped-native-trace.js | 单次调用的选择、跟踪、停止、清理 |
| tools/scoped_trace.py | 组装同一运行时代码及验证事件 |
| tools/scripts/startup-native-observer.js | 复用启动模块观察和 Interceptor 边界 |
| tools/check_startup_observation.py | 目标自然调用验证，Trace 为显式选项 |
| tools/check_scoped_trace.py | 自有 fixture 的限额/取消/实例选择测试 |

## 后续优先级

1. 解释并压缩范围外块事件；以相同实例和偏移对齐 Java 方法、JNI 注册地址与 Trace。
2. 补 JNI 动态注册及更早 SO 初始化接入点，逐步覆盖当前 Application 回调之前的执行。
3. 增加长时间运行和多次冷启动稳定性，再做体积裁剪。

当前交付是基本块 Trace，入口被 Interceptor 重定位的指令及排除路径不构成完整指令日志。
通用单步、寄存器控制、整机暂停和内核/EL2 控制仍属于后续能力。
