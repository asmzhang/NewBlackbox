# 用户提供 APK 的容器内插桩验证

2026-11-24，使用小米 23049RAD8C / Android 13 / ARM64，在现有启用插桩的 NewBlackbox
宿主中验证 `com.twuppt.oeghtzfdih` 1.2.0（灵感记事本）。本轮只新增 PC 验证脚本和记录，
没有修改宿主或 Gum/GumJS，也没有重新编译 APK。

输入文件：`D:\work\test\com.twuppt.oeghtzfdih_1.2.0.APK`。
SHA-256：`5184bdfc64eb5643dc9bb4d4837fcf14601c3e08e2dda9761ddb4e664e847da7`。
宿主沿用 `artifacts/NewBlackbox-P3-arm64-debug.apk`。

## 验证范围与结果

先完成已启动进程的第一轮验证，再停止并冷启动 BlackBox，重新从容器列表启动目标 APK。
最后一轮目标 PID=31018，16 项检查全部通过。

| 项目 | 结果 |
|---|---|
| 目标进程 | Java 生命周期、GumJS 及 PC 控制看到同一 PID、目标包名 |
| 实际 Application | `com.twuppt.oeghtzfdih.init.App` |
| ClassLoader | `com.x.AgentActivity`、Java Bridge 工厂和目标运行时描述一致 |
| 保护后的代码可见性 | ClassLoader 路径含 `code_cache/i11111i111.zip`，没有复制或修改该代码 |
| Java Hook | 观察 `android.app.Activity.onResume`，保留原调用与行为；通过重新打开目标触发 |
| 本轮命中的实际 Activity | `com.umeng.message.inapp.UmengSplashMessageActivity`，来自目标 ClassLoader |
| 目标 SO | MMKV、libn、Bugly、capnproto、ogre 及保护壳 SO 可见 |
| 延迟加载观察 | `Process.attachModuleObserver` 捕获到脚本安装后的加载事件 |
| Native Hook | 在目标进程内对自有 `engine_probe_add` 修改返回值 42 → 142 |
| Trace | 限定自有探针 SO；`engine_probe_mix` 产生 1 个基本块事件，计算仍为 16.5 |
| 消息回传 | nonce、`01 02 03 04` 二进制、中文与 emoji 均正确 |
| Hook 清理 | Native 返回值恢复 42；移除 Java Hook 后再次打开目标不再产生相应事件 |
| 应用状态 | 目标资源 ID 恢复可见，PID 不变，控制通道仍可使用 |

Java 验证观察的是目标进程的真实 Activity 生命周期调用，不修改应用业务返回值。
Native 验证只执行我们自己的探针函数。目标业务 SO 仅做模块观测，没有猜测其函数签名或调用其未知导出。

## 冷启动发现的时序

初始模块快照包含：

- `lib96a2a63ac96069721f48baac0bd17fed.so`（保护壳）
- `libcapnproto.so`
- `libogre.so`
- `libmmkv.so`

脚本安装后的真实加载事件包含：

- `libBugly_Native.so`
- `libn.so`

随后 PC 显式加载 `libengine_probe.so`，观察器也收到其新增事件，之后才安装探针 Hook。
模块观察直接使用已集成的 Gum API，没有另加一套 dlopen Hook 引擎。

第一轮冷启动的校验错误地要求 libn 已经出现在初始快照，因此给出失败；原始事件实际上
已经捕获了其后续加载。已将校验修正为结合初始快照和后续新增事件，并重新冷启动复测通过。
没有采用额外延时来把模块伪装成初始化完成时已加载。

这说明 `Application.onCreate` 完成不能视作“所有 SO 已加载”。当前脚本是在该阶段后由 PC
安装，不能据此声称已经捕获最早的保护壳初始化、全部 JNI_OnLoad 或构造函数。

## 复现

前提：手机已安装启用 `-Instrumentation -Control` 的 Debug 宿主，且该记事本已导入 BlackBox。

```powershell
python tools/check_target_compatibility.py --serial 3e6f1443 --restart-host --exercise-ui --output artifacts/p4-target-cold-start.json
```

`--restart-host` 只停止并重开 BlackBox，不重启手机、不清除应用数据。
脚本从可见的“灵感记事本”条目读取坐标，不使用固定坐标。返回目标后等待 UI 空闲，并检查
目标资源 ID。整个验证不创建、编辑或删除笔记。

已经知道当前 PID 时也可指定 `--pid`，但“加载后新增探针模块”检查需要探针在脚本安装前
尚未驻留；推荐使用上面的冷启动命令，以确保每次具有相同前提。

实现文件：

- `tools/check_target_compatibility.py`：PC 流程、UI 切换及结果判断。
- `tools/scripts/target-compatibility.js`：ClassLoader、Java 生命周期、模块观察、探针 Hook/Trace。

证据：

- `artifacts/p4-target-compatibility.json`：最初已启动进程的通过记录。
- `artifacts/p4-target-cold-start.json`：最终冷启动 16 项通过记录及启动前后 PID、生命周期和 UI 资源 ID。
- `artifacts/p4-target-first-cold-attempt.log`：原先初始快照判断不当的诊断记录。

随后新版宿主已再次通过上述 16 项回归，并完成 MMKV、libn、ogre 的真实实例绑定及符号地址核对，
见 [INSTANCE_BINDING.md](INSTANCE_BINDING.md)。长期运行、多进程、独立的新 ClassLoader、
目标业务函数的 ABI 与函数级 Hook/Trace，仍需分别验证。
