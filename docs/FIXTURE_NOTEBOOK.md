# 纸页笔记：可正常操作的自有测试 APK

2026-11-25，当前版本 0.2.1，包名 `dev.nativeengine.fixture`。
0.2.1 在原笔记应用中增加独立 AsyncFixture 测试类与最长 30 秒的 Java/Native 等待点，
供异步取消和资源寿命验证；笔记界面及数据库不变。当前 P16 宿主默认直接使用 Frida JS，
导入 tools/examples/fixture-direct.js 可在自有目标验证 Java/Native 调用与 Hook；详见 P16_JS_WORKSPACE.md。

## 两个 APK 的角色

- NewBlackbox：用户选择的工具宿主。本地 Debug APK 加入了正在开发的引擎能力；此前的“实验版”只是对这一构建状态的称呼，没有新增另一种产品。
- 纸页笔记：原 engine-fixture 的完善版本，是被分析的目标应用。可以直接安装使用，也可以导入 NewBlackbox。

0.2.0 完善了正常笔记应用及验证辅助程序；后续 P12 已完成最小 Gadget 接管与手机分析页。

## 应用功能

- 笔记列表、标题/正文编辑、新建和保存。
- SQLite 本地存储、搜索、收藏筛选、编辑后重启恢复。
- 未保存内容提示、继续编辑/放弃、删除确认和取消。
- 独立的“测试工具”页：输入文本执行 Java→JNI→Java 回调，显示 Java/Native/循环计算结果。
- 前台持续采样可以暂停/开启；暂停后仍能手动校验。
- 默认前台采样沿用旧 fixture 行为，供已有 Hook/Trace 自动验收使用；不会在应用后台继续循环。

目标 APK 已移除 engine-core 依赖，不包含分析引擎、Gadget 或工具脚本。
它只打包自己的 `libengine_fixture.so`；应用使用 Android 原生界面和 SQLite，没有新增第三方 UI/数据库依赖。

原 `Fixture.java` 方法与签名保持不变。Native 加法、JNI 文本回调及 Native Trace 等入口继续存在。
NoteRepository 等正常应用代码也可作为方法索引、参数和对象分析的目标。

## 真机验证

设备：小米 23049RAD8C，Android 13 / ARM64。

| 验证组 | 通过项数 |
|---|---:|
| 系统独立安装：真实 UI、SQLite、重启及 JNI 校验 | 23 |
| NewBlackbox 容器：同样的真实操作流程 | 23 |
| 0.2.0 当时在 P11 基线上的统一调用/Hook/Trace 会话回归 | 26 |
| 0.2.0 当时在 P11 基线上的 Java/JNI/对象/异常回归 | 101 |
| 0.2.0 当时在 P11 基线上的 SO 实例绑定回归 | 26 |
| 合计 | 199 |

UI 验证通过实际可访问节点定位控件，新增/编辑/收藏/搜索/重启/删除一篇唯一测试笔记，
读取 SQLite 核对持久化结果，并确认原有笔记未被删除。运行完成后清理测试创建的笔记。
中文和 emoji 的 JNI 回调已验证，原函数结果仍为 42 / 42 / 45。

上述 199 项是 0.2.0 当时的验收记录。后续 P12 已定位并修复旧端点、Binder UID 与 Trace 卸载问题；
P13 使用 runtime_revision=5 的宿主。最新回归以 P13_ASYNC_CALLS.md 和 p13-summary.json 为准，
不将历史 199 项重复计入最新总数。

独立安装和容器中的 APK SHA256 已核对一致。
更广泛的 Android 版本、ABI、后台行为与长期使用尚未覆盖。

## 构建与复现

工程内使用已安装的 JDK21、Android SDK、NDK 28.2.13676358：

```powershell
python tools/build.py --target fixture --offline
adb -s 3e6f1443 install -r engine-fixture\build\outputs\apk\debug\engine-fixture-debug.apk
python tools/check_notebook_ui.py --serial 3e6f1443 --mode standalone --output artifacts/notebook-standalone.json

# 使用 NewBlackbox 的正常导入功能更新容器中的纸页笔记，再运行：
python tools/check_notebook_ui.py --serial 3e6f1443 --mode container --output artifacts/notebook-container.json
```

容器启动辅助程序会重启宿主，仅用于自己的测试目标。独立安装 UI 测试只重启纸页笔记。
`tools/fixture_control.py` 同时兼容旧标签 Native Engine Fixture 和新标签纸页笔记。

源码主要位于 engine-fixture/；界面测试程序为 tools/check_notebook_ui.py。
报告保存在 artifacts/notebook-*.json，界面截图保存在同目录。
