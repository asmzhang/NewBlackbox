# 换机交接清单（2026-11-30 定格，2026-12-11 更新为 stock 6.3.9 基线）

## 0. 三十秒看懂

真机（免 root，跑在 BlackBox 容器里的普通 App 进程）上的**全栈可编程动态分析引擎**：
Java/ART/native/SO 四层的直接调用、hook、bounded trace 都走同一套 `AnalysisSpec`，每个结论
落进证据账本（observed / inferred / unknown），导出只给元数据。PC 驱动为主
（`tools/nb.py run`、`engine_console.py`、回归 runner）；手机端可独立操作，但只是可选辅助
（外部 intent 投递 + 脚本工作区 + resident `scripts`），正式 UI 永久后置。

## 1. Git 状态（已收尾）

| 仓库 | 本地分支 | 远端同步 | HEAD |
|---|---|---|---|
| NewBlackbox | `asmzhang` | origin/asmzhang 0/0（a85ec73 已推） | `a85ec73` |
| frida-c | `stock-6.3.9` | origin/stock-6.3.9 落后 1（本地 `.gitignore` 提交待推） | `79398ac8` |

- 两仓库工作区干净（`git status --porcelain` 空）。
- NewBlackbox 远端有旧 tag `main`（c170aed），推送会报
  `dst refspec main matches more than one`；必须全限定：
  `git push origin asmzhang:refs/heads/main asmzhang:refs/heads/asmzhang`。
- frida-c 自包含：vendored deps（5.5 万文件）随 git 走，clone 即可构建。
  `frida-java-bridge` 是 **npm 6.3.9 原样**（sha256 `5F3CA540…`，无补丁）；唯一改动在
  `subprojects/frida-gum/bindings/gumjs/generate-runtime.py`：生成时叠加 20 行 ARM32 容错
  （`Instruction.parse` / `ThumbRelocator` 遇 noreturn 后的填充）。因此生成物
  `runtime-priv/.../android.js` 与 npm 源**故意不同**，由 deps.lock 单独钉
  `generated_hashes.android_js_normalized`。

## 2. 新机克隆（保持并列目录）

**工作分支是 `asmzhang`，不是 main**——克隆必须显式指定（origin/main 只是同内容镜像）。
deps.lock 以 `../frida-c` 相对路径引用，两仓库必须在同一父目录下：

```powershell
mkdir D:\work\test; cd D:\work\test
git clone -b asmzhang https://github.com/asmzhang/NewBlackbox.git
git clone https://github.com/asmzhang/frida-c.git
```

## 3. Git 之外需重建的部分

只有一项：**SDK/NDK 与 JDK 本身**（二进制工具链，不在任何仓库里）。其余全部自动化：

| 项 | 旧机位置 | 新机做法 |
|---|---|---|
| Android SDK/NDK | `D:\platform\Android\Sdk`（NDK 25.2.9519653、cmake 3.31.6、platform-tools/adb） | **无需编辑任何文件**：`tools\build.py` 依次从 `--sdk-root` → `ANDROID_HOME` → `ANDROID_SDK_ROOT` → PATH 上的 `adb` 反推 → `local.properties` → 常见默认路径发现 SDK，并自动写回 `local.properties` |
| Python 验证 venv | `frida-c\build-verify-client`（未跟踪） | `python tools\bootstrap_env.py` 自动建 venv 并装 `frida==16.7.19`（与设备端 `GUM_FRIDA_VERSION` 对齐）；已存在且版本匹配则不动。网络受限或新 venv 解释器出网被杀软拦时，用 `--find-links <wheel 目录>`（`pip download frida==16.7.19 --only-binary=:all: --no-deps -d <目录>` 先备好）走 `--no-index` 离线安装 |
| JDK 21 | gradle 工具链 | 由 `tools\build.py` 解析/复用；缺失时报错信息直接指出需要的路径 |
| 构建产物 | `artifacts/`、`build-*`、`runtime-priv`、`gumquickscript-java.h` | 全部由构建再生；生成物单源自动再生，**禁止手改** |
| 设备环境 | AOSP API33 arm64（`0B111FDD4004NS`，本轮主测）、Redmi marble API33（`3e6f1443`）、API35（`22251FDF60004E`）；宿主 + fixture APK | `tools\build.py` + `adb install -r -d`；`tools\fixture_control.py` 起目标 |
| 验收证据 | `artifacts/*.json`（gitignored，1.4GB 级） | **不需要拷**：回归阶梯自己生成；历史证据按需从旧机拷 |

## 4. 新机验证四步

```powershell
# 0) 工具链预检 / 自愈：SDK 发现 + local.properties + venv + frida 钉版本 + NDK/cmake
python tools\bootstrap_env.py --output work\tmp\env.json   # 期望 passed=true；失败项在 checks 里
python tools\bootstrap_env.py --check                      # 只检查不修改（回归阶段 F0-env 就跑这个）
#   出网受限时：先 pip download frida==16.7.19 --only-binary=:all: --no-deps -d wheels
#               再 python tools\bootstrap_env.py --find-links wheels

# 1) 依赖契约：deps.lock 的 frida-c 提交 / android.js sha256 / 导出符号 / 生成物新鲜度
python tools\nb.py doctor                     # 期望 status=PASS（12 项）

# 2) 构建（Windows 用基座 python，见 §5 杀软坑）
<base-python> tools\build.py --instrumentation --standard-gadget --probe --control --target engine
#   SDK 自动发现；需要显式指定时再加 --sdk-root <SDK路径>
#   产物：artifacts/instrumentation-jni/arm64-v8a/libengine_instrumentation.so + app\build\outputs\apk\debug\*.apk

# 3) 全量回归（33 阶段，顺序执行，约 25–30 分钟）
$env:STAGE_TIMEOUT='900'
<python> tools\regression\run_regression.py --serial <设备序列号>
#   期望：artifacts/regression-summary.json → failures=[] / allpass=true
```

锁定基线（`deps.lock`）：
- frida-c commit `79398ac8dd852882155f4368eeea13936d0143fa`（分支 `stock-6.3.9`）
- npm 源 android.js sha256 `5F3CA5406930383D0EF72756EE75E66F1095FE5153F0C6A3288637CDD5C8F615`
- 生成物 android.js（EOL 归一化）`DD97B319DEA3B29E3922E443F87DD9FE07CA6836CB917E14C3B43C881E74FD2E`
- `patch_series: none`（P18 补丁退役，理由见 `docs/UPSTREAM_MULTI_SCRIPT_LIMIT.md`）
- offset_spec `api33-arm64:jni16/quick24`

回归基线（`tools/regression/run_regression.py`，**33 阶段**）：判据只有一条——报告
`artifacts/regression-summary.json` 里 `failures=[]`、`allpass=true`。其中两阶段是**有意
xfail**（`P18-reload_after` / `P18-same_method`，上游多脚本替换限制，见
`docs/UPSTREAM_MULTI_SCRIPT_LIMIT.md`）；xfail 计为通过，但报告里仍是 `passed=false`，
看结果时认 `status` 字段，不要只看 `passed`。

## 5. 已知坑位（防重复踩）

设备与测试
- `start_fixture(serial)` 返回元组 `(pid, runtime)`，不是 dict。新装 APK 后的**第一次**启动要付
  dexopt 预热，15 秒经常不够（表现为 `AssertionError: Fresh fixture did not initialize`）；
  现已改成"点一次等 25 秒、再点一次等 25 秒"，冷启动失败不再拖垮整个阶段。
- `p18_control.py` 的变体是位置参数，不是 `--variant`；已提交的可移植版在
  `tools/regression/p18_control.py`。
- P17 各 check：功能组要 `--serial`，本地组（E12/F0/F1）不要 `--serial`。
- 并行跑设备回归会互相干扰（UIAutomation / fixture 状态争用），一律顺序执行。
- 第三方 App 抢焦点会让阶段卡死（本轮实测 `com.hylztn.helper` 自弹 ChatActivity）：
  先 `adb shell am force-stop com.hylztn.helper` + `input keyevent 3`，并把
  `STAGE_TIMEOUT` 设为 900 秒（runner 默认 3600，卡死要等一小时）。
- 分析页在 ScrollView 里：uiautomator 会 dump 出屏幕外的节点，直接 tap 其中心会点空。
  `check_phone_scripts.py` 会先把节点滚进屏幕 10%–90% 带内再点，控制台文本要
  `scroll_to` 才能读到。
- `am start --es KEY <value>` 的值里不能有空格（`adb shell` 会重新切分参数）；
  要传空载荷就用 0 字节文件，别用空字符串（`adb shell` 丢弃空参数，exit 255）。

构建与依赖
- **`local.properties` 只能用正斜杠**：它是 Java Properties 文件，`sdk.dir=D:\Android\Sdk`
  里的反斜杠是转义符，AGP 收到的是 `D:AndroidSdk`，gradle 报
  `The filename, directory name, or volume label syntax is incorrect`
  （`SdkLocator.validateSdkPath` → ERROR_INVALID_NAME）。`tools/build.py` 现在无条件写
  `sdk.dir=D:/...` 并保留文件里的其它键；`bootstrap_env.py` 用**原始行**比对
  （`raw_sdk_dir_line()`），所以坏文件会被判失败并修好，而不是被"规范化"后蒙混过关。
- 构建陷阱已根治：`generate-runtime.py` 每次镜像 vendored `node_modules`，
  CMake `DEPENDS` 含 deps 下的 JS；仍不要手改 `runtime-priv/`、`gumquickscript-java.h`。
- **构建参数四个一组，缺一个就白装**：`--target engine --instrumentation --standard-gadget
  --probe --control`。
  - 缺 `--probe --control`：fixture 不写 probe 报告（`probe_requested:false`），所有阶段报
    `Fresh fixture did not initialize`——看起来像引擎坏了，其实是 APK 没带探针。
  - 缺 `--instrumentation --standard-gadget`：gadget 不映射（`/proc/<pid>/maps` 里 0 个
    libfrida-gadget），resident 不启动，P18 报 `resident state never matched pid`。
  - `--standard-gadget` 必须与 `--instrumentation` 同用（`tools/build.py` 内有断言）。
- Windows 杀软坑：`frida-c\build-verify-client\Scripts\python.exe`（venv 启动器）被腾讯电脑管家
  判为不可信，其拉起的 java 写打开任何文件都被拒（`gradle-8.14-bin.zip.lck (拒绝访问)`）；
  改用基座 python（如 `%LOCALAPPDATA%\mise\installs\python\3.12.13\python.exe`）跑 `tools\build.py`。
  回归 runner 用 venv python 无妨（回归不拉 java）。
- 同一杀软还会拦**新建 venv 的解释器出网**：`bootstrap_env.py` 建完 venv 后由该解释器跑
  `pip install`，实测会长时间零字节卡住（同一台机器上基座 python 下载同一个 wheel 只需 3 秒）。
  处置：`pip download frida==16.7.19 --only-binary=:all: --no-deps -d wheels` 用基座 python
  备好 wheel，再 `bootstrap_env.py --find-links wheels` 离线安装（实测 5 秒装好并可 import）。
- 入口脚本只有 Python：构建 `tools/build.py`、回归 `tools/regression/run_regression.py`；
  没有 .ps1/.sh/.bat，也就没有执行策略与 `$LASTEXITCODE` 陷阱。

工具链自身的坑（改这些文件前必读）
- **不要用 PowerShell 正则改写含中文的源码/文档**：PS 5.1 的 `Get-Content -Raw` 对无 BOM 的
  UTF-8 按 ANSI 解码，再 `Set-Content` 写回会把中文变成不可逆乱码（0x81/0x8D 等被替换为
  U+FFFD）。改中文文件只用编辑工具。
- `checklib.write_report(report, output)` 的 `output` 必须传 `str(path)`，否则
  `json.dump` 报 `TypeError: Object of type WindowsPath is not JSON serializable`。
- `tempfile.gettempdir()` 在 `TEMP` 未设置时会回落到当前目录，临时载荷会撒进仓库根；
  测试脚本一律把暂存文件写到 gitignored 的 `work/tmp/`。
- `adb pull` 截图请先 `screencap -p /sdcard/x.png` 再 pull；PowerShell `>` 重定向会写坏 PNG。
- 验收输入基线：`tools/regression/baseline/` 快照 + `tools/baseline_reports.py` 的 `bootstrap()`
  会在缺文件时按字节补齐（绝不覆盖已有文件）。

平台边界（别再重复排查）
- **API 35（Android 15）跑不了 Java hook，这是 ART 的符号问题，不是配置或版本问题。**
  实测：Pixel 6（sdk=35）的 `/apex/com.android.art/lib64/libart.so` 动态符号表里
  `art::interpreter::DoCall<...>` **一个都没有**（`N3art11interpreter` 只剩
  `UnstartedRuntime::Initialize`），而 API33 的机器导出 4 个 `interpreter6DoCall`。
  frida 的三条正则（API≤22 / ≤33 / 34-or-apex）全匹配不到 → 抛
  `Unable to find method invocation in ART; please file a bug`
  （`frida-java-bridge/lib/android.js` 2182/2189，调用点在 2145 的
  `ensureArtKnowsHowToHandleReplacementMethods`，**用到 Java replacement 就必走**）。
  上游最新 `frida-java-bridge@7.1.0` 是同一套代码、同一句报错，所以**升级 frida 无效**。
  结论：验收基线固定在 API33（`deps.lock` 的 `offset_spec=api33-arm64:jni16/quick24`）；
  API35 只当"能装能启动、native 侧可用"的兼容位，要支持 Java hook 得另立研究项
  （`art::interpreter::Execute` 不在动态符号表，需按 libart 特征码定位）。
  注意区分两种失败：P22 的 ART 预热重试（`bridge.c`，500ms×60）只覆盖 API33 上"早期挂载时
  realm 被判死"的抖动窗口；API35 是符号永久缺失，重试只会按指纹提前放弃。

## 6. 两条入口的边界（别混用）

| 入口 | 谁用 | 是否连设备 | 说明 |
|---|---|---|---|
| `tools/nb.py doctor/capabilities/bind/call/scope/campaign/query/export` | PC | 否 | 只读本地证据，绝不重跑设备；`check_nb_stable_surface.py` 用 grep 机械保证 nb.py 无设备 token |
| `tools/nb.py run --spec <json> --serial <id>` | PC | 是 | 声明式驱动：一份 `AnalysisSpec` → 一份报告；传输实现在 `tools/nb_run.py`，`instance_id:"auto"` 由活体模块表绑定并记入 `driver.auto_instances` |
| `tools/engine_console.py` | PC | 是 | 逐原语交互（targets/modules/start/tasks/submit） |
| 分析页 intent 投递（`ACTION_VIEW`/`ACTION_SEND`） | 手机 | — | 唯一的无 PC 入口：只填编辑器、**绝不自动执行**；48 KiB / 严格 UTF-8 / 拒 NUL |
| 脚本工作区（预设 + `files/scripts` + 系统选择器） | 手机 | — | 全人工操作；同理不自动执行 |
| resident `scripts` 数组 | 无人值守 | — | 引擎启动即加载，最多 8 条目、实际只保留一个活脚本，余下记 `skipped/SCRIPT_LIMIT` |
