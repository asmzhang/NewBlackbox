# P12：手机独立任务与标准 Frida 接管

2026-11-25。已在小米 Android 13 / ARM64 / 4 KiB 页上完成一个明确的交接闭环：

手机 NewBlackbox 启用目标并创建 Java 观察任务 → 标准 frida-python 接管同一任务 →
PC 卸载适配脚本并断开 → 任务继续运行 → 手机通过 Binder 查看和停止原任务。

## 当前可用范围

- 工具仍是一个 NewBlackbox APK，右上角菜单新增“分析会话”。
- 此页当前操作 User 0 的应用主进程；可选择目标，启用、启动、刷新、接回手机控制、开始和停止 Java 观察。
- 输入完整类名、方法名及参数类型 JSON 数组，观察窗口为 60 秒。
- 任务、Java 服务及对象引用由目标进程持有；PC 连接只持有适配脚本。
- PC 只读连接不抢操作权。明确 takeover 后修改；heartbeat 每秒续期，6 秒无续期后交回手机。
- 手机可明确接回，旧控制代次随之失效。已经受理的调用不等于被交接取消。
- PC 重连后能够使用原任务和对象句柄；原对象不是序列化后重建。
- 专家原始 Frida 脚本可以绕过产品 API，不能将产品操作权规则误称为对任意脚本的强制隔离。

这不是全部手机分析功能已完成。手机页当前没有完整 Java/Native 调用编辑器、Native 观察/Trace 配置页；
这些能力的原 PC 入口和脚本仍保留为回归与迁移基线。P11 的全部异步取消/阻塞/Native 租约边界也未因此完成。

## 一个运行时，两种入口

```text
NewBlackbox 分析页
  └─ Bcore 现有 Binder 链路
         ↓
目标进程 ResidentRuntime：任务、对象、控制代次
         ↓
同一个 libengine_instrumentation.so
  ├─ 原 JNI 脚本/模块适配
  ├─ Gadget 标准连接
  └─ 一套 Gum/GumJS/QuickJS、Java Bridge、Interceptor、Stalker
         ↑
标准 frida-python / frida-tools + resident-client.js
```

Gadget 与原适配源码链接到同一个共享库，共用 Gum/GumJS；没有在原库旁边再加载另一个 Gadget。
标准客户端脚本和驻留 Java 服务的实际调度线程 ID 已核对一致。
frida-c 的生成 Core 源码没有改；构建期仅延迟 Gadget 的自动入口，待真实 JavaVM 可用后启动。

新构建 runtime_revision=4；engine.describe 明确提供 standard_frida_transport 与 resident_tasks 标志。
原连接所有的普通脚本保持原寿命，目标所有的驻留脚本采用独立 InstrumentationSession。
普通 PC disconnect/reset 不会隐式卸载驻留任务。目标进程退出则对象、地址和任务实例全部失效。

标准监听只绑定 loopback，使用每进程随机 token。token 和选定端口保存在该目标的私有状态文件，
不输出到默认 UI、交付说明或公开日志。没有添加 Frida Server 或外部 Android 工具 App。

## 手机使用

1. 导入并运行目标，例如自有“纸页笔记”。
2. 在 NewBlackbox 右上角菜单进入“分析会话”。
3. 选择目标，点击“启用并启动目标”，再返回此页刷新。
4. 示例类名：dev.nativeengine.fixture.Fixture；方法：javaValue；参数类型：["int"]。
5. 点击“开始观察”，打开目标让函数自然执行，返回此页查看收到的事件数。
6. PC 接管后会显示“PC 控制”；手机明确接回或 PC 掉线后可以继续操作。
7. “停止观察”接回手机控制并停止原观察任务。任务状态与脚本卸载状态分开，最终 script_id=0。

启用会在该目标私有目录写 nativeengine-resident.json，供目标启动后初始化；首次在已运行主进程启用时也可刷新初始化。
本阶段没有停止整个运行时的 UI；停止观察会移除 Hook，驻留 Java 服务保留到进程结束。
多用户和多目标子进程的选择尚未实现；配置默认只匹配应用主进程，防止子进程覆盖主进程端点文件。

应用退后台可能被系统冻结。界面会在已知目标 PID 上检查冻结状态，提示先打开目标；不自动改变系统冻结设置。
这不保证目标在后台持续执行。PID/运行时不一致时须重新刷新，不使用旧端点连接另一个进程。

## PC 标准入口

已验证组合：frida==16.7.19，frida-tools==13.7.1。使用已有隔离环境：

```powershell
D:\work\test\frida-c\build-verify-client\Scripts\python.exe tools/resident_console.py --serial 3e6f1443 --package dev.nativeengine.fixture
```

resident_console.py 只发现私有端点并建立本次 adb 转发，随后调用官方 frida-tools REPL，不实现另一个终端。
退出后删除本次转发。不要用系统其它版本的 frida 误接。

控制台加载 tools/scripts/resident-client.js。其标准 rpc.exports 为：

- status：只读状态。
- takeover：明确取得操作权。
- relinquish：立即交回手机。
- request(method, params)：操作驻留核心。当前 method 支持 java、modules、task.start、task.stop。
- identity：核对 PID、线程与 Frida 运行时。

Python 使用相同脚本的 script.exports_sync；可直接参照 tools/check_resident_handover.py。
Java/JNI/对象参数仍沿用 JAVA_CALLS.md 中的格式。请求返回 Promise，并不等于目标函数可硬取消。

## 本轮发现与修复

1. 旧测试未校验状态文件的 PID，可能读取上一个进程的端点，从而得到 connection closed。
   现已要求报告 PID 与本次启动 PID 一致。采用同一旧构建复测即可通过；没有把失败笼统归因于 Gadget。
2. Binder.getCallingUid 在 Bcore 中被虚拟化，导致本机宿主请求被错误拒绝。
   新增仅供适配调用的原始 Binder UID 查询，从已存在的原始 JNI 函数取得身份；保留宿主 UID 校验。
3. 迁移后的本地 Trace 脚本漏掉 Gadget 自身的 Stalker 排除范围。Gadget 将自身映射从脚本枚举中隐藏，
   原有枚举过滤无法发现该范围；这导致 Trace 后 script.unload 超时。
   对齐官方 ScriptEngine 的 invader-range 排除并在 JS 线程安装后，会话与 Trace 四场景回归通过。
4. GumJS 16.7.19 的 Stalker.garbageCollect 返回 void。原封装误把它当作完成布尔值。
   现记录脚本清理请求；原生清理完成以宿主 script.unload 真正返回为准。

保留了失败记录与诊断日志；没有将它们加入通过计数。

## 验收

| 检查组 | 通过数 |
|---|---:|
| 实际手机界面与 PC 接管/断开/停止 | 20 |
| 标准客户端、对象跨重连、同调度线程 | 22 |
| 原统一会话：Java/Native/Trace/脚本与清理 | 26 |
| Java/JNI/对象/数组/异常回归 | 101 |
| SO 实例绑定 | 26 |
| 插桩协议 | 11 |
| 原 RPC 协议 | 7 |
| 原命令行 | 9 |
| Trace：返回、块限额、时间限额、手动停止 | 101 |
| 用户 APK 透明兼容回归 | 16 |
| 用户 APK 只读方法/JNI 声明索引 | 13 |
| 合计 | 352 |

官方 frida-tools 控制台另有真实连接及表达式执行日志，不叠加到上述检查计数。
自有 fixture 现在是正常可操作的纸页笔记，独立于宿主，不含分析引擎。
主动函数调用仍仅用于自有 fixture 与标准库；用户 APK 只做透明观察、只读元数据与自有 probe 回归。

本轮确认同一路径 SO 在重连前后没有增加实例，并确认对象句柄仍指向保留对象。
没有验证全系统暂停、寄存器/断点、硬取消、native 崩溃隔离或任意 Android 版本兼容。

## 复现与留存

```powershell
python tools/build.py --target engine --probe --control --instrumentation --standard-gadget --offline
D:\work\test\frida-c\build-verify-client\Scripts\python.exe tools/check_resident_handover.py --serial 3e6f1443 --output artifacts/p12-standard-handover.json
D:\work\test\frida-c\build-verify-client\Scripts\python.exe tools/check_phone_handover.py --serial 3e6f1443 --output artifacts/p12-phone-handover.json
```

测试会重启小米上的 NewBlackbox，操作自有 fixture 的配置，结束后删除该测试配置；不清除笔记或用户 APK 数据。
原 P11 APK 和源码快照保留。仍使用 asmzhang 分支，未提交/推送。下一步优先补齐调用的异步/取消验收，
再迁移 Native/Trace 驻留任务；JNI 注册地址关联后续单独推进。完整 GUI 继续后置。
