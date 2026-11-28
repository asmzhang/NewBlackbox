# P15：同一手机/PC 驻留任务中的 Native Trace

2026-11-25。本轮将既有 Stalker、CModule 原生事件接收器及限定范围逻辑接入 ResidentRuntime，
复用 P14 的 Native 任务、具体 SO 实例绑定、事件队列和引用释放路径。
没有增加 Android 工具 App，也没有另写 Trace 引擎。当前 runtime_revision=7，能力标志 resident_native_trace。

## 记录范围

选择一个实际 SO 实例及一个导出函数，等待第一次进入后，在该调用线程上记录目标映射内的基本块。
返回、块数预算、时间预算或手动停止会结束记录；目标函数继续执行。
任务等待所有在途函数返回、脚本清理请求发出，并实际卸载脚本后，才释放 SO 引用。
脚本的 Stalker.garbageCollect 请求标志与实际 script.unload 完成分开显示，不将 void 返回值当作完成证明。

支持一个驻留 Trace，同时可有一个 Java 观察及一个 Native 观察。只允许一个具体实例、一个导出函数；
等待窗口为 100..300000 毫秒，默认 60000；单次记录预算：

| 配置 | 默认 | 范围 |
|---|---:|---:|
| max_blocks：目标块计数上限 | 2048 | 1..8192 |
| max_samples：保留块样本上限 | 32 | 1..128 |
| max_ms：单次记录时间上限 | 100 | 1..500 毫秒 |

外部模块、已知可执行映射和 ARM64 外部 PLT 排除沿用原实现；边界事件另外计数、限额和归因。
本轮未扩展为逐指令、寄存器变化、访存或跨线程追踪，也不保证任意壳/动态代码的范围归因完整。

## 手机操作

1. NewBlackbox 的“分析会话”选择目标，启用并启动；仍限 User 0 主进程。
2. 观察类型选择“Native Trace”，填写 SO 名称筛选并刷新，明确选择实际映射。
3. 输入单个导出名，例如自有纸页笔记的 fixture_trace，设置块数/样本/毫秒预算。
4. 开始任务后打开目标，触发所选函数。函数快速返回时任务会很快自动结束。
5. 返回刷新，查看进入状态、停止原因、目标块数、样本数及脚本是否已卸载。
6. “样本预览”读取最近一个有结果的 Trace，显示前 8 条块偏移；完整样本可通过标准 PC 分页读取。
7. “停止观察”只停止当前选择的 Trace 类型，可接回手机操作权；不会停止同时运行的 Java/Native 观察。

PC 接管、卸载适配脚本、断开连接都不重建此任务。等待入口的 Trace 在 PC 断开后仍由手机目标进程持有，
可以由手机停止，或者继续等目标触发。函数已经进入并返回时，则按原预算和生命周期结束。
目标进程退出会使旧对象、地址、任务 ID 和结果失效，不承诺跨进程重启恢复。

## 标准 Frida API

使用既有 resident-client.js。先明确 takeover，再提交：

```python
api = script.exports_sync
api.takeover()
task = api.request('task.start', {
    'kind': 'native.trace',
    'instance_id': selected_instance_id,
    'symbol': 'fixture_trace',
    'duration_ms': 60000,
    'max_blocks': 2048,
    'max_samples': 32,
    'max_ms': 100,
})
# 打开目标或显式调用已确认 ABI 的自有函数，使它进入。
status = api.status()
page = api.request('task.trace', {'task_id': task['task_id'], 'offset': 0, 'limit': 32})
```

task.trace 返回 claimed/active/returned/cleanup_requested/script_unloaded，以及六种原始 Trace 事件。
事件名为 scoped-trace-armed/enter/stopped/return/attributed/cleaned。
块样本在 events['scoped-trace-stopped']['samples'] 中；每页最多 32 条，total_samples 与 next_offset 用于续读。
结果未产生时 events 可以为空；入口前取消后 total_samples=0。
停止使用 task.stop；须检查终态、script_id=0 与 binding_held=false 才表示任务资源已释放。

api.status 的任务和事件历史仅保留块样本数量，完整块数组通过 task.trace 读取。
结果留在目标进程内，随最近最多 16 条任务记录保留；淘汰已清理的旧任务时，其结果同时失效。
这避免每次手机状态刷新重复传输全部块样本，也避免新增结果服务或数据库。

## 真机检查与复现

| 本轮检查组 | 通过项数 |
|---|---:|
| 驻留 Trace：真实映射、五类结束、分页及卸载 | 158 |
| Trace 手机真实操作、PC 交接与块样本预览 | 33 |
| 驻留 Native 观察与在途停止回归 | 45 |
| Java / Native 手机交接回归 | 46 |
| 异步调用、取消、对象与 SO 寿命 | 69 |
| 标准 Frida 交接、重连与共享线程 | 22 |
| 原会话、Java/JNI、实例、协议与命令行 | 180 |
| 原 Trace 六场景 | 130 |
| 用户 APK 的只读声明索引与兼容回归 | 29 |
| 合计 | 712 |

宿主 SHA256：`52f57236bc05b0da7221a2f9a2a00028aae6939d49edf4a7864085cee8df230f`。
已核对手机安装包与构建产物一致。测试结束后操作权归手机，观察/Trace 任务、SO 任务引用、
异步调用、执行租约和对象句柄均已清理；本次测试配置与 adb 转发已移除，保留其他设备已有转发。
源码仍在 asmzhang 分支，未提交/推送。纸页笔记保持 0.2.1，未重复计入 P13 的 CRUD 结果。


小米 23049RAD8C，Android 13/API 33，ARM64，4 KiB 页。自有纸页笔记仍为 0.2.1，未修改目标 APK。
主动调用只用于自有 Fixture/AsyncFixture 和标准库，用户 APK 只做透明观察、只读索引和自有 probe 回归。

```powershell
python tools/build.py --target engine --probe --control --instrumentation --standard-gadget --offline
D:\work\test\frida-c\build-verify-client\Scripts\python.exe tools/check_resident_trace.py --serial 3e6f1443 --output artifacts/p15-resident-trace.json
D:\work\test\frida-c\build-verify-client\Scripts\python.exe tools/check_phone_handover.py --serial 3e6f1443 --kind trace --output artifacts/p15-phone-trace.json
```

手机测试先暂停自有目标的持续采样，验证待触发任务的接管、断线继续和手机取消；
再从手机创建新任务，通过目标的正常“运行一次校验”按钮自然触发 Trace，核对结果与样本预览。
测试结束恢复原采样开关，删除本次配置和 adb 转发，不删除笔记。

系统冻结可能暂停目标执行；界面沿用冻结提示，不能据此保证后台持续运行。
停止记录无法强制终止函数；持续不返回或无法归零的调用会保留脚本/SO 并显示 stopping。
Native 崩溃隔离、硬取消、任意目标/Android 兼容，以及标准 Native 大整数的无损传输仍未完成。
下一步优先补同一手机页面的最小 Java/Native 调用编辑，继续复用已有异步执行核心。
