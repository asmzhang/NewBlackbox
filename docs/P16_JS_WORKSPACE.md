# P16：直接使用 Frida JS

> 当前实现已更新至 P17/runtime_revision=9，见 P17_CODE_CLEANUP.md。
> 手机日志改为点击刷新保留窗口；下文 790 项及 APK 哈希是 P16 的历史结果。

2026-11-25。NewBlackbox 的同一“分析会话”页默认打开 JS 脚本工作区。
脚本通过现有 GumJS/QuickJS 加载；Java 调用、Native 调用、Hook 和 Trace 都直接写在脚本中。
本轮没有增加专用调用表单、脚本语言或新的执行器。旧观察表单放在“观察预设”中供兼容和回归。

## 手机操作

1. 选择目标，启用并启动，返回刷新。
2. 在“JS 脚本”输入文件名与源码，或点击“导入 JS”使用 Android 文档选择器打开 UTF-8 `.js` 文件。
3. 点击“加载”。脚本直接执行，不套观察预设的生命周期函数，也不自动到期。
4. 点击“日志”读取 `send()`、`console.log()`、异常和二进制消息；P17 每次点击刷新目标保留的最近窗口。
5. 点击“卸载”真正卸载当前脚本；卸载后仍可读取保留日志。

每个目标保存一份私有编辑草稿，离开页面再回来可以继续编辑；草稿不会自动执行。
重新加载需要先卸载当前用户脚本。手机页关闭、PC 适配脚本卸载或 PC 断开都不隐式卸载用户脚本。
目标进程退出则脚本和内存状态失效，草稿还在宿主，须重新加载。

最小示例：

```javascript
Java.perform(function () {
  const Fixture = Java.use('dev.nativeengine.fixture.Fixture');
  console.log('pid=' + Process.id);
  send({ java: Fixture.javaValue(41), jni: Fixture.nativeAdd(20, 22) });
});
```

此示例只针对自有纸页笔记。可导入的完整 Java/Native 调用与 Hook 示例位于 tools/examples/fixture-direct.js。
真实目标需自行确认类、ClassLoader、具体 SO 映射及 ABI；不会从导出名猜签名。
底层已有目标 ClassLoader 初始化前缀，用户源码其余部分不做重写或转换。

Stalker 可直接在脚本中使用，和官方脚本一样由脚本管理 follow/unfollow、预算和引用。
专项测试用一份普通 JS 直接创建既有 EngineScopedNativeTrace，挂 Interceptor 并采集真实基本块，
没有通过 Native Trace 预设调用它。这个示例所需的源代码拼接只是复用现成 Trace 实现，非新协议。

## PC 与同一份脚本

PC 沿用官方 frida-python / frida-tools，通过已有 resident-client.js 操作手机持有的脚本：

```python
api = adapter.exports_sync
api.takeover()
task = api.request('task.start', {
    'kind': 'script', 'name': 'analysis.js', 'source': source,
})
page = api.request('task.logs', {'task_id': task['task_id'], 'after': 0, 'limit': 8})
api.request('task.post', {
    'task_id': task['task_id'],
    'message': {'type': 'command', 'value': 'hello'},
})
api.request('task.stop', {'task_id': task['task_id']})
api.relinquish()
```

task.post 对接原生 Frida `recv()`，可选 data_base64 沿用已有二进制通道。
task.logs 是只读请求，不要求抢占手机操作权；加载、post 和卸载仍要求当前操作权。
PC 也可直接使用官方 Session.create_script/load/exports 接口加载自己持有的脚本；
这些脚本保留官方连接寿命，不会因此变成手机持有的脚本。产品操作权规则也不能隔离任意专家脚本。
本轮没有重写官方 REPL、Java Bridge、Interceptor、Stalker 或 Frida RPC。
直接 JS 的 NativeFunction 可以使用 Frida Int64/UInt64；已用自有 fixture_wide 验证大于 2^53 的整数输入/输出，
并通过 toString() 回传无损十进制值。原数值型项目 Native RPC 的精度限制不代表直接 JS 路径也有该限制。
手机持有脚本的 rpc.exports 尚无通用手机调用面板，可用标准 recv/post 或 PC 自己的标准 Script 对象。

## 日志与输入范围

- 源码限 48 KiB UTF-8，拒绝空源码、NUL、无效 UTF-8 导入；文件名最多 128 个字符。
- 脚本元数据保留名称、字节数和源码 SHA256；状态刷新不携带整份源码或日志。
- 每脚本最近最多 128 条 / 128 KiB 日志，旧记录滚动丢弃并报告数量和游标缺口。
- 一页最多 16 条 / 24 KiB，单条超过 16 KiB 时保留明确标记的预览；不伪装为完整消息。
- 底层已有消息/二进制/总队列限额继续有效，超过底层限额会计入 events_dropped。
- 手机显示最近约 16000 个字符；P17 每次刷新重新读取保留窗口，完整窗口可通过 PC 分页读取。
- JS 异常记录为 error，不伪装成整个脚本或目标已经终止；计时器等仍可继续。
- 原始 `send({event:'engine-task-state',...})` 只是日志，不会改变脚本生命周期。

最近最多 16 条任务元数据共用既有保留窗口；淘汰旧终态任务会同时淘汰其日志。
没有增加数据库、日志服务器或任务平台。

## 本轮发现的 Java Hook 边界

真机复现：同进程中一份用户 JS 安装 Java Hook，另一份 Java 观察预设也安装 Java Hook，
随后按不同顺序卸载时，在 ART nterp/NativeSession.libraryPath 路径发生 SIGBUS。
本地 Java Bridge 16.7.19 源码显示，各脚本实例直接修改并恢复共享 ART quick 入口；
这一现象与多实例补丁恢复次序冲突相符，但没有因此宣称所有相关根因已修复。

当前稳定范围采用明确限制：一个目标同时只加载一份用户脚本，并与旧 Java 观察预设互斥。
Native 观察和 Native Trace 可以与该脚本并行。旧冲突场景在加载前被拒绝，避免再次进入已复现的崩溃路径。
一个用户脚本内可以同时管理多个 Java/Native Hook，不受“一份脚本”限制而被拆成多个 App 或专用表单。
官方 PC 自己加载的专家脚本可绕过此产品限制，使用者需要协调 Java Hook 运行时。

卸载交给 GumJS 的原生脚本卸载逻辑。普通 Java/Native Hook、计时器、消息处理器和 Trace 的卸载有真机验证；
脚本自行写入的内存、文件或业务副作用不会自动回滚。同步无限循环、阻塞调用、Native 崩溃和强制取消没有隔离。
标准直接 JS 调用仍应遵守目标线程要求；可使用 Java.scheduleOnMainThread 或脚本自己的线程策略。

## 复现

```powershell
python tools/build.py --target engine --probe --control --instrumentation --standard-gadget --offline
D:\work\test\frida-c\build-verify-client\Scripts\python.exe tools/check_resident_scripts.py --serial 3e6f1443 --output artifacts/p16-resident-scripts.json
D:\work\test\frida-c\build-verify-client\Scripts\python.exe tools/check_phone_scripts.py --serial 3e6f1443 --output artifacts/p16-phone-scripts.json
```

只在自有纸页笔记和标准库上主动调用。用户 APK 继续只读元数据、透明观察和自有 probe 回归。
设备范围仍为小米 Android 13/API 33、ARM64、4 KiB 页；本轮不推出任意 Android/目标兼容。
原 P15 APK 和报告保留，源码仍在 asmzhang 分支，不提交/推送。

| 本轮验证组 | 通过项数 |
|---|---:|
| 原始 JS：Java/Native/Hook/Stalker、日志、消息、异常、断线和卸载 | 59 |
| 手机真实编辑/导入/加载/日志/卸载及 PC 交接 | 19 |
| 原驻留 Trace 与手机 Trace 回归 | 191 |
| 原 Native 观察、手机 Java/Native 交接 | 91 |
| 原异步调用、标准接管和 Java/JNI/实例/协议/命令行 | 271 |
| 原 Trace 六场景与用户 APK 只读/兼容回归 | 159 |
| 合计 | 790 |

当前宿主 SHA256：`e22117042663793d082eda398a00f2ccfb16f2f6bbcbb729114e88abe8d3a9e3`。
手机安装包与构建产物已核对一致；结束后控制权归手机，脚本/预设/Trace、调用、对象句柄和 SO 任务引用已清理。
测试自己的配置与 adb 转发已移除，保留其他设备已有转发；原目标笔记数据和 fixture 0.2.1 不变。
未把历史 P13 的 CRUD 检查重复计入本轮结果。

