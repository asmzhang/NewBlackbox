# 统一命令行与目标会话首版

入口：tools/engine_console.py。Android 端使用同一个 NewBlackbox 宿主；
任务仍运行在实际目标进程里的同一 Gum/GumJS/QuickJS 栈。
普通托管任务需要 runtime_revision >= 2，Java 工作线程服务需要 >= 3。
当前 P17 宿主为 runtime_revision=9；手机默认直接 Frida JS，操作见 [P16_JS_WORKSPACE.md](P16_JS_WORKSPACE.md)。
P17 收敛状态与日志，旧 Java 服务按需加载，日志刷新变化见 [P17_CODE_CLEANUP.md](P17_CODE_CLEANUP.md)。
标准 Frida 和手机独立任务操作见 [P12_HANDOVER.md](P12_HANDOVER.md)，
异步 Java/Native 调用与驻留 Native API 见 [P13_ASYNC_CALLS.md](P13_ASYNC_CALLS.md)。
驻留 Native 观察与手机 SO 选择见 [P14_NATIVE_OBSERVER.md](P14_NATIVE_OBSERVER.md)。
驻留限定 Trace、手机预算配置与 task.trace 分页结果见 [P15_RESIDENT_TRACE.md](P15_RESIDENT_TRACE.md)。
本文件中的自制命令行保留为原能力迁移及回归入口，不再继续扩展通用终端。
P10 在相同宿主上加入 Java 方法索引、对象与主动调用，详见 [JAVA_CALLS.md](JAVA_CALLS.md)。

```powershell
python tools/engine_console.py --serial 3e6f1443
```

进入后：

```text
targets
connect 当前PID
modules libc.so
start {"kind":"java.observe","class_name":"android.app.Activity","method":"onResume","argument_types":[],"duration_ms":15000}
start {"kind":"native.observe","instance_id":"从 modules 选择的实例ID","symbols":["getpid"],"duration_ms":15000}
tasks
watch 5
stop 返回的任务ID
disconnect
quit
```

实例 ID、PID 与任务 ID 都以当前返回值为准。恢复界面时 onResume 才会自然执行；
安装成功、窗口完成和实际命中是三件不同的事，details 中保留独立计数。

## 共用的 API

```python
from engine_session import TargetSession

with TargetSession(serial, pid) as session:
    modules = session.modules("libexample.so")
    task = session.start_task({
        "kind": "native.observe",
        "instance_id": selected_instance_id,
        "symbols": ["confirmed_export"],
        "duration_ms": 15000,
    })
    session.poll()
    events = session.events(task["task_id"])
    session.stop_task(task["task_id"])
```

kind 支持：

| kind | 配置 |
|---|---|
| java.observe | class_name、method、显式 argument_types |
| native.observe | instance_id、1..32 个 symbols |
| native.trace | instance_id、一个 symbol、max_blocks/max_samples/max_ms |
| script | 原始 source，命令行也可指定 path |
| java.service | java 命令按需建立，一个连接一个；跨请求保留对象 |

托管任务 duration_ms 范围为 100..60000，默认 15000。
Java/Native 观察保留原调用，不读取参数或返回数据；原始脚本继续支持完整 Gum 脚本能力。
主动调用通过 call_native 或控制台 call 显式提供 ABI，不会从导出名称猜签名。
Java/JNI 调用使用 call_java/construct_java 或控制台 `java {"operation":...,"params":...}`，
提供准确参数、返回类型和 static/receiver；方法索引只返回声明，不提供 native 注册地址。
java.service 持续到显式 stop/reset/disconnect，不受观察任务 duration_ms 窗口限制。

## 任务与事件

一个连接集中读取原队列，按 owner + script_id 归属任务。
事件增加 workspace_id、control_session_id、context_epoch、generation、task_id 和 source_owner_id，
保留原序号、单调时间、原始消息和二进制数据。
event_id 表示 PC 接收顺序；源队列序号与单调时间另行保留。
当前未承诺跨线程/跨队列的全局执行顺序或确定性重放。

本地事件历史同时限制条数与字节数，默认 2048 条/4 MiB；本地与远端丢弃数分别显示。
stop 只停止指定任务，reset 清理连接任务并推进本地 generation，
disconnect 卸载连接所有的脚本并释放普通 pin；仍在运行的异步工作单独保留参数与 SO 引用至实际返回。
任务 ID 不会在 reset 后复用；这些连接所有的任务与目标所有的驻留任务遵循各自寿命。

实例 pin 由会话共用。后端要求所有连接脚本卸载后才允许显式释放 pin，
因此某个 Native 任务结束、其它 Java 任务仍在运行时，会显示 release_pending。
最后一个脚本卸载后再释放。

同一 Java 重载只允许一个托管观察任务；同一会话只允许一个托管 Trace 同时存活。
Native 托管观察停止采集后，保留在途返回回调至其归零，之后才卸载脚本和释放 SO 引用。
原始脚本需要调用方自行协调其自定义修改。

startup 命令显式接入已有的进程级启动观察。它与普通任务共用事件视图，但保持进程所有权；
普通 reset/disconnect 保留它，startup_dispose 才显式释放启动队列。

## 状态和交互

可发现设备与宿主 UID 下的控制 socket，发现过程不会抢占已连接目标。
连接时仍校验真实 runtime PID 和上下文。冻结状态报告 TARGET_FROZEN；
连接丢失或上下文变化会使旧任务失效，重连后创建新任务。

原服务仍只支持每进程一个控制连接，空闲超时为 15 秒。
交互式命令行在等待输入时每 4 秒发送一次轻量状态请求；
它使用同一连接和锁，不新增设备服务。

调用执行工作单元、异步状态和取消/引用寿命已实现并验收。
完整 GUI、跨进程重启恢复和阻塞调用的强制中止尚未实现。
GUI 后续只需调用这组 API；近期核心优先级见 [PANORAMA.md](PANORAMA.md)。
