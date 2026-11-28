# 启动阶段自然 Native 调用观察

后续 P7 已完成目标自然调用的限定基本块 Trace，见 [SCOPED_TRACE.md](SCOPED_TRACE.md)。

2026-11-24，在 asmzhang 分支完成。当前启用插桩的宿主已安装到小米 23049RAD8C / Android 13 / ARM64。
本轮未提交或推送。

## 结论

启动后再挂钩时，选定的 MMKV/ogre 函数在恢复界面和只读导航期间均为 0 次；
同一观察器在 libc.getpid 上能捕获 304 次自然调用，说明不能把这些 0 次归因于 Hook 失效。
将安装时机移到 before_create_application 后，捕获到目标自己的自然执行。

最终验收 PID=21606，15 秒观察窗口，脚本装载约 63.20 ms，
早于 before_application_on_create 约 117.85 ms。

| 模块 | 函数 | 调用次数 |
|---|---|---:|
| libogre.so | vmInterpret | 202 |
| libogre.so | cacheInitial | 1 |
| libogre.so | getCacheClass | 2816 |
| libogre.so | getJNIWrapper | 202 |
| libmmkv.so | JNI_OnLoad | 1 |
| libn.so | Java_com_bytedance_ad_common_interal_Nano_n | 1 |

MMKV 的 mmkvInitialize、mmkvInitialize_v1、getDefaultMMKV、getMMKVWithID、
decodeBool/Int32/Int64/Double/Bytes 均为 0，不能宣称这些入口已覆盖。
15 个 Hook 成功安装；每个函数最多采样 4 次，得到 15 对进入/退出事件；
无脚本错误或事件丢失。计数与事件采样分别限额。

未主动调用目标业务函数，未读取参数、返回数据或指针所指内容。观察原调用时记录
模块路径、实际基址、函数偏移、线程 ID 和调用方模块偏移。

## 实现与生命周期

使用原有 Gum + GumJS + QuickJS，新增 StartupObservation 作为进程级的启动脚本所有者。
它与普通连接脚本共用进程内 Gum 运行时、JNI 适配库、Unix socket 和事件格式，
拥有单独的有界队列；没有新增通信服务或 Hook 引擎。

显式配置放在目标 files/nativeengine-startup.json，仅在 Debug + Control 开关开启时，
于进程首次 before_create_application 阶段检查一次：

```json
{"package":"目标包名","window_ms":15000,"source":"显式 GumJS 脚本"}
```

- 配置文件最大 60000 字节，源码沿用 48 KiB 限制；窗口范围 1000..60000 ms。
- Java 工作线程使用传入 ClassLoader 准备脚本，不再回取主线程正持有的 TargetRuntime 监视器。
- 应用主线程最多等待准备约 5 秒。超时仅结束等待；generation 使迟到结果无法发布，
  工作线程结束后负责关闭自己的会话。无法强制终止阻塞的原生操作。
- 模块观察复用 Process.attachModuleObserver，以精确模块名和目标路径片段筛选；
  仅在该 ELF 自身的函数导出中找符号，并核对地址位于该映射和可执行内存内。
- 启动观察脚本在窗口结束前停止监听并输出计数，Java 所有者随后卸载脚本；
  队列留存，供 PC 连接读取，直到显式 dispose 或进程退出。
- 启动脚本不属于某次 PC 连接，普通断开和 session.reset 不释放它；
  startup.stop 卸载脚本、保留队列，startup.dispose 同时释放队列。
- 停止、释放和超时会使仍在准备的任务失效。preparation_pending 表示后台是否仍在退出；
  disposed=true 并不意味着一个尚未返回的原生加载已被硬取消。

| RPC | 行为 |
|---|---|
| startup.describe | 当前状态、准备/就绪/主线程返回时间、是否仍在准备 |
| startup.events.poll | 沿用 max_events=1..16，消费启动队列 |
| startup.stop | 停止并保留已采集队列 |
| startup.dispose | 停止并释放队列，支持重复调用 |

有状态 RPC 仍要求当前 session_id、context_epoch，且 Application.onCreate 已完成。
startup.describe 可读取状态。script_id 在停止后的状态中是历史记录，不表示脚本仍存活。

## 验证

构建日志 artifacts/p6-engine-build.log；独立保留产物 artifacts/NewBlackbox-P6-arm64-debug.apk。
常规 app/build/outputs/apk 的当前产物也是启用引擎的 P6 构建，后续 baseline 构建会覆盖它。

```powershell
python tools/build.py --target engine --probe --control --instrumentation --offline
python tools/check_startup_observation.py --serial 3e6f1443 --output artifacts/p6-startup-observation.json
python tools/check_startup_cancellation.py --serial 3e6f1443 --output artifacts/p6-startup-cancellation.json
```

第一个工具只冷启动已导入的记事本，观察自然执行；同时加载普通 Java 脚本验证
两个所有者共存和队列隔离。工具结束释放启动队列并删除自己的配置文件。
如果配置文件已存在，保留它并报错。UI 操作根据实际 XML 找图标，等待目标资源出现，不猜坐标。

第二个工具只针对自有 Native Engine Fixture。它用 6 秒的准备脚本触发 5 秒等待上限，
在 preparation_pending=true 时调用 dispose，确认迟到脚本未发布、退出后完成清理，
随后普通脚本仍可运行。该延迟诊断不用于用户提供的目标 APK。

本轮验收：

| 项目 | 通过项数 |
|---|---:|
| 目标启动自然调用、时序、共存、隔离、清理 | 19 |
| 自有 fixture 准备超时与取消 | 7 |
| 目标 APK 原有 Java/Native/探针 Trace 回归 | 16 |
| 自有 fixture 统一插桩回归 | 12 |
| SO 实例绑定回归 | 26 |
| RPC 线协议回归 | 7 |

Python 编译、JavaScript 语法和 git diff --check 通过。Pixel 6 的 tcp:2199 转发保留。
两份测试配置均已删除。本轮没有新增目标业务函数 Trace 的成功证据。

## P6 阶段的下一步优先级

1. **P1：自然调用的限定 Trace（P7 基本块版已完成）。** 复用当前启动配方，优先选择实际命中过的
   libn.so JNI 导出，再考虑 libogre.so:vmInterpret。只跟一次调用的当前线程，
   按实际模块基址限定范围，限制时长、块数和输出；先验证结果不变、停止后应用继续运行。
2. **P2：更早的 JNI/SO 初始化覆盖。** 以已知遗漏为依据补 Application 创建前之外的接入点，
   再逐步覆盖 JNI 注册与构造阶段。当前回调并不保证早于所有 SO 构造器或 JNI_OnLoad。
3. **P3：稳定性和体积。** 完成反复冷启动、异常退出和长期观察测试，再裁剪未使用运行时与构建依赖。

现有能力仍属于目标进程内插桩，整机暂停、通用单步、内核或 EL2 控制不在本轮实现范围。
