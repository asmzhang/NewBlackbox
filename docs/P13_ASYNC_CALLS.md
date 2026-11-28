# P13：异步调用、取消与资源寿命

2026-11-25。继续使用同一个 NewBlackbox 宿主、目标进程内的驻留核心和标准 Frida 客户端。
本轮复用已有 CallExecutor，没有增加执行框架或 Android 工具 App。
自有目标“纸页笔记”更新为 0.2.1，仅增加独立测试类和最长 30 秒的等待函数，笔记界面与数据结构不变。

## 这轮补齐什么

- 驻留核心加入 Native `call.submit/status/cancel/release/list`，标准 PC 断开后继续持有调用和 SO 引用。
- 与原连接接口共用提交、状态、取消和结果释放实现，不复制一套执行器。
- 临时实例绑定只用于提交；提交后由调用自己的 NOLOAD 引用保留实际 SO 映射，临时绑定立即释放。
- 通过 `process_outstanding` 和 `native_call_leases` 分别核对实际未结束调用和 Native 调用引用。
- 修复旧 Python SDK 的 `wait_call`：reset 后已是 detached/invalidated 时立即返回，不再等到超时。
- 新宿主 `runtime_revision=5`，`engine.describe` 增加 `resident_native_call` 能力标志。

Gum/GumJS/QuickJS、Java Bridge、Interceptor、Stalker 与标准 Gadget 仍在同一个共享库中。
手机“分析会话”页仍是 P12 的 Java 观察入口；本轮完成核心 API 和真机验证，没有新增完整调用编辑页。

## 执行与取消语义

真实函数体运行在 `engine-call-*` Java 工作线程；GumJS 线程负责解析、提交、编码结果和事件。
每个执行器有 2 个工作线程、8 个排队位置。所有执行器共用每目标进程 16 个未结束调用的上限，
已断开连接中尚未返回的函数仍占用该限额。Java 服务及后端分别限制最多 32 条保留调用记录。

| 情况 | 实际行为 |
|---|---|
| queued 时取消 | 移出队列，不进入函数，释放参数和 Native 引用 |
| Java 正在运行时取消 | 发出 Thread.interrupt；方法响应中断并抛 InterruptedException 后才变为 cancelled |
| Java 忽略中断 | 继续 running；正常返回可以是 succeeded，同时保留 cancel_requested=true |
| Native 正在运行时取消 | 记录请求并尝试线程中断，保持 running 直到真实返回，不宣称函数已停止 |
| 运行中 release 调用记录 | 返回 CALL_BUSY，保留工作参数、对象引用和 SO 引用 |
| 等待超时 | 停止客户端等待；不取消、不重试、不回滚函数副作用 |
| 释放结果记录 | 清理该调用元数据；结果中另有对象句柄时仍需显式释放句柄 |

主线程、Looper 或业务线程亲和性仍需要后续执行策略。这里的工作线程不是应用主线程。
同步形式的 Java invoke/construct 也通过同一工作线程提交，再异步回传结果；SDK 的同步等待不改变函数执行位置。
原 `call.bound` 同步 Native RPC 仍保留；阻塞函数使用异步 `call.submit`。

## 所有权与断开

| 入口 | PC 断开或 reset 后 |
|---|---|
| 驻留核心：标准 resident-client.js | 调用、对象、结果仍归目标运行时；控制权过期交回手机，重连可查询原 call_id |
| 原连接：EngineClient / TargetSession | 未执行项取消，运行项发中断后脱离连接；对象和 SO 引用保留到函数真正返回，旧 ID 不交给新连接 |

原连接 reset 的 detached 是“本连接已放弃管理”，不是“函数执行完毕”。
跨连接的进程限额仍计入这些脱离连接的函数，防止反复重连绕过上限。
目标进程退出则上述对象、地址、调用 ID 和引用全部失效。

## 标准 PC API

使用已加载 `tools/scripts/resident-client.js` 的官方 frida-python Script，先明确 takeover：

```python
api = script.exports_sync
api.takeover()
modules = api.request('modules', {'name': 'libengine_fixture.so'})['instances']
# 此示例要求只有一个映射；多实例时须明确选择要调用的映射。
assert len(modules) == 1
selected = modules[0]
call = api.request('call.submit', {
    'instance_id': selected['instance_id'],
    'symbol': 'fixture_add',
    'return': 'i32',
    'arguments': [{'type': 'i32', 'value': 20}, {'type': 'i32', 'value': 22}],
})
import time
while True:
    state = api.request('call.status', {'call_id': call['call_id']})
    if state['state'] in {'succeeded', 'failed', 'cancelled'}:
        break
    time.sleep(0.02)
# succeeded 后读取 value；失败时读取 error。
# 需要取消时可另发 call.cancel，但仍须等真实终态。
api.request('call.release', {'call_id': call['call_id']})
api.relinquish()
```

上面是自有 fixture 的 API 格式示意，实际程序必须等到终态后 release。
Native 参数类型是 i32/i64/f32/f64/ptr/cstr，不能把 Java 参数的 int/long 名称直接用于 Native ABI。
Java 调用仍通过 `request('java', {'operation': 'submit', 'params': ...})`，其签名和对象格式见 JAVA_CALLS.md。
Java 状态、取消、结果释放使用该 Java 服务的 call.status/cancel/release；Native 使用驻留顶层同名操作。
列举结果会显示各自所有权范围，进程未结束调用计数则跨执行器汇总。

## 真机验证

设备：小米 23049RAD8C，Android 13/API 33，ARM64，4 KiB 页。
主动调用仅用于自有 AsyncFixture/Fixture 与标准库；没有调用用户 APK 的业务方法。

专项 `tools/check_async_calls.py` 共 69 项通过，阻塞时一次控制请求实测约 32 毫秒（不是性能保证）。验证：

- 两个 Java 工作线程阻塞时，控制请求仍响应，GumJS 计时器与自然 Java Hook 继续。
- 排队取消不进入 Java/Native 函数；可中断 Java 真正结束，不响应中断的函数保持运行状态。
- 释放对象句柄并触发 GC 后，已受理工作仍能使用它持有的真实 Java 对象。
- 异步异常展开成原 IllegalArgumentException，并释放工作资源。
- 2 运行 + 8 排队、结果保留上限及拒绝提交后的引用回收。
- PC 断开后驻留 Java/Native 调用继续，原对象、call_id 与结果可在重连后继续使用。
- 原 SDK reset 立即 detached，实际运行体仍占用进程限额并保留资源。
- 独立 SO 副本的原始模块/绑定引用和连接全部释放后，运行中调用仍保留映射；真实返回后副本卸载。
- 连续关闭 7 个连接留下 14 个运行体，再加 2 个驻留调用；新提交被进程上限拒绝且不泄漏引用。
- 最终未结束调用、Native 调用引用、调用记录和对象句柄均为 0，原 nativeAdd 返回 42。

SO 卸载测试曾被测试脚本自己的 `getExportByName` 干扰：Gum 会为名称查询缓存 dlopen 句柄。
现通过枚举本 ELF 的函数导出取得地址，避免观察脚本自己增加引用。
保留失败记录作为诊断，不计入通过结果；没有修改生成的 Frida Core 源码。

| 本轮验证组 | 通过项数 |
|---|---:|
| 异步调用、取消、断开、对象与 SO 寿命专项 | 69 |
| 手机真实操作与标准 PC 接管 | 42 |
| 原统一会话、Java/JNI、SO 实例、协议与命令行 | 180 |
| Trace 六场景：返回、块限额、时间、手动、入口前取消、128 样本 | 130 |
| 纸页笔记独立安装和容器内正常操作 | 46 |
| 用户 APK 的只读声明索引与透明兼容回归 | 29 |
| 合计 | 496 |

本轮宿主 APK SHA256：`04328f01a393fb23adbe16df814f168ea4b7161c7599316eff970e1bafcb29b9`。
fixture 0.2.1 SHA256：`205e5eab4d6d3e337a170339e5f4413718c369f61f44775cbd47f09b4aa2765c`。
手机实际安装的宿主、独立 fixture 与容器 fixture 已分别核对；两处 fixture 均与构建产物一致。
结束后控制权为 phone，测试配置与 adb 转发已清理，未结束调用/Native 引用/调用记录/对象句柄均为 0。
闲置驻留 Java 服务仍随目标进程存在；没有遗留观察 Hook 或 Trace 任务。

复现：

```powershell
python tools/build.py --target engine --probe --control --instrumentation --standard-gadget --offline
python tools/build.py --target fixture --offline
D:\work\test\frida-c\build-verify-client\Scripts\python.exe tools/check_async_calls.py --serial 3e6f1443 --output artifacts/p13-async-calls.json
```

先安装宿主并将新的 fixture APK 导入现有容器；更新覆盖安装保留原笔记。
测试使用有界等待点，结束时释放等待点、对象与调用记录，恢复原 fixture 配置并删除自己的 adb 转发。
用户 APK 的回归只观察生命周期、读取声明和调用自有 probe。

## 当前边界与下一步

不提供硬取消、Native 崩溃隔离、任意方法的线程兼容或完整调试器控制。
应用内异步工作线程不能隔离 native 崩溃；隔离进程又不能直接共享目标进程的 Java 对象。
本轮只验证上述设备组合和有界自有函数，不能推出任意 Android/任意目标兼容。
标准 Frida 适配中的 Native 数值经过 JSON/JS Number；本轮没有验证超过 2^53−1 的 64 位整数无损传输。
此类 Native 大整数不能按无损能力使用，需补显式字符串编码；Java long 已沿用十进制字符串格式。

下一步迁移已有 Native 观察预设到驻留核心，复用实例绑定与现成脚本，
验证手机启动 → 标准 PC 接管 → 断开继续 → 手机停止，再以同一路径迁移限定 Trace。
完整 GUI、JNI 注册地址关联和纯 SO 环境继续按全景优先级逐项推进。
