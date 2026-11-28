# P14：手机与标准 PC 共用 Native 观察任务

2026-11-25。NewBlackbox 同一“分析会话”页加入 Native 观察，复用现有 native-observer.js、
managed-native-observer.js、Interceptor、实际 SO 实例绑定和事件队列，没有新增工具 App 或另一套 Hook 引擎。
目标仍是自有正常应用“纸页笔记”0.2.1；fixture 没有新增依赖或改动笔记功能。

## 手机操作

1. 在 NewBlackbox 导入并启动目标，进入“分析会话”，选择 User 0 的应用主进程。
2. 启用并启动目标，返回刷新；目标被系统冻结时先打开目标。
3. 观察类型选择“Native 函数”，填写 SO 文件名筛选，点击“刷新 SO”。
4. 从当前实际映射中选择实例；列表优先显示基址和实例 ID，同路径多实例必须明确选择。
5. 填写导出符号 JSON 数组，例如自有 fixture 的 `["fixture_add"]`。
6. 默认窗口 60 秒，可选 5 分钟。开始后打开目标，使函数自然执行。
7. 返回刷新可查看原任务 ID、调用样本数、SO 实例、偏移、引用状态和丢弃事件数。
8. 切回 Java 可独立操作 Java 观察。停止按钮只停止当前选择的观察类型。

同一目标可以同时保留一个 Java 观察和一个 Native 观察任务。Native 任务可包含 1..32 个显式导出，
拒绝重复名称/同地址别名、依赖库符号及已失效实例。参数或返回值仍不采集，保持原调用语义。
任务窗口限 100..300000 毫秒，默认 60000；每符号最多 256 个采样调用，计数/事件缓冲均有上限。
高频场景可能丢事件，会报告 events_dropped；当前不是完整、持久化的事件浏览器。

## 同一任务与 SO 引用

Native 任务由目标 ResidentRuntime 持有。手机走现有 Bcore Binder，PC 走标准 Frida 及 resident-client.js。
接管只改变操作权，不重建运行时或重新安装 Hook。PC 脚本卸载/断开后，任务和 SO 引用继续存在，
操作权无心跳 6 秒后交回手机。重连可继续查看原任务。

任务内部保留实际实例的 NOLOAD 引用，绑定 ID 不发布给操作端。
普通连接共享绑定的保守释放规则继续保留；任务独占绑定只在它自己的脚本卸载后释放，
因此停止 Native 不需要卸载仍在使用的驻留 Java 服务或 Java 观察。
任务结束信息可继续查看，最近最多保留 16 条；只淘汰已清理的终态记录。

停止时先停止采集。若仍有函数执行中，状态为 stopping，控制请求保持响应，脚本和 SO 引用继续保留。
等在途函数返回、回调完成并 detach 后，才进入终态、卸载脚本和释放引用。
这不是取消目标函数；若函数一直不返回或持续重叠执行而无法归零，任务可以持续显示 stopping。

实际测试暴露了立即 Interceptor.detach 的问题：它会漏掉在途调用的 onLeave，造成计数永久不归零。
现将 detach 延迟到该监听器的活动调用归零，等待期间不再采集新样本。
这沿用现有托管任务生命周期，没有增加外部调度服务。

## 标准 PC API

官方 Frida 客户端加载原 resident-client.js，明确 takeover 后：

```python
api = script.exports_sync
api.takeover()
instances = api.request('modules', {'name': 'libengine_fixture.so'})['instances']
assert len(instances) == 1  # 多实例时应明确选择，而非取第一个
task = api.request('task.start', {
    'kind': 'native.observe',
    'instance_id': instances[0]['instance_id'],
    'symbols': ['fixture_add'],
    'duration_ms': 60000,
    'max_samples': 32,
    'max_calls': 100000,
})
state = api.status()
api.request('task.stop', {'task_id': task['task_id']})
# 继续查看原任务：终态、script_id=0、binding_held=false 才表示清理完成。
api.relinquish()
```

原始专家脚本不受这些产品操作权规则的强制隔离；使用者须协调自行安装的 Hook 和 SO 引用。
当前 runtime_revision=6，能力标志为 resident_native_observer。

## 验证范围

小米 23049RAD8C，Android 13/API 33，ARM64，4 KiB 页。
真实手机操作验证使用观察到的 UI 节点，主动调用仅用于自有 fixture 和标准库；用户 APK 只做透明观察和只读索引。
测试保留原有笔记数据，使用测试自己的配置和 adb 转发，结束时回收。

| 本轮检查组 | 通过项数 |
|---|---:|
| 驻留 Native、两类观察共存、SO 副本、在途停止与清理 | 45 |
| Native 手机实际操作与标准 PC 交接 | 24 |
| Java 手机实际操作与标准 PC 交接回归 | 22 |
| 异步调用、取消、断开、对象与 SO 租约回归 | 69 |
| 标准 Frida 交接、对象重连与共享调度线程回归 | 22 |
| 原会话、Java/JNI、实例、协议及命令行 | 180 |
| Trace 六场景 | 130 |
| 用户 APK 只读声明与兼容回归 | 29 |
| 合计 | 521 |

本轮宿主 SHA256：`d9074475e654ee5a8167bad1bc6fc5a73326eba42dae65446b704eff10bdb808`。
源码仍在 asmzhang 分支，未提交/推送。P13 安装包与报告保留；fixture 仍为 0.2.1，未将此前 CRUD 检查重复计数。

复现：

```powershell
python tools/build.py --target engine --probe --control --instrumentation --standard-gadget --offline
D:\work\test\frida-c\build-verify-client\Scripts\python.exe tools/check_phone_handover.py --serial 3e6f1443 --kind native --output artifacts/p14-phone-native.json
D:\work\test\frida-c\build-verify-client\Scripts\python.exe tools/check_resident_native.py --serial 3e6f1443 --output artifacts/p14-resident-native.json
```

完整图形编辑、Native 参数/返回值修改、驻留 Trace、无导出偏移入口和 JNI 注册地址关联仍待后续完成。
硬取消、Native 崩溃隔离、内核/EL2 调试和其它 Android/ABI/页大小兼容没有在本轮实现。
P13 标准接入 Native 大整数的 JSON/JS Number 精度限制仍存在。
