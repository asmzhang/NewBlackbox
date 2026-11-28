# tools/regression/run_regression.ps1 — 全量回归统一 runner（审计 ① F2 入库）
# 取代 work/run_f1_regression.ps1（历史，gitignored）。顺序执行避免设备竞争（UIAutomation/fixture 冲突教训）。
# 用法：
#   pwsh -File tools\regression\run_regression.ps1 [-Serial 3e6f1443] [-Python <venv python>] [-Summary artifacts\regression-summary.json]
# 阶段表：
#   F0-doctor(12) → P18×4 → P1-core(17) E1(16) E2(24) E3(24) E4(18) E5(32) E6(27) E7(29) E8(19) E9(35)
#   E10(29) E11(39) E12(47) F0-surface(33) F1-integrity(32) → P17 九组(22/26/101/61/45/158/69/19/11=512)
# 注意：P18 用系统 python（历史可跑）；其余用 frida-c 兄弟仓 venv（frida 16.7.19）。
# start_fixture 返回 (pid, runtime) 元组——不是 dict。
param(
    [string]$Serial = '3e6f1443',
    [string]$Python = '',
    [string]$Summary = ''
)
$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
if (-not $Python) {
    $candidate = Join-Path (Split-Path -Parent $root) 'frida-c\build-verify-client\Scripts\python.exe'
    if (Test-Path $candidate) { $Python = $candidate } else { $Python = 'python' }
}
$sysPy = 'python'
$art = Join-Path $root 'artifacts'
New-Item -ItemType Directory -Force -Path $art | Out-Null
if (-not $Summary) { $Summary = Join-Path $art 'regression-summary.json' }
$script:failures = @()
$script:rows = @()

function Log($text) { Write-Output $text }

function Read-Passed($reportPath) {
    if (-not (Test-Path $reportPath)) { return $false }
    try {
        $data = Get-Content -LiteralPath $reportPath -Raw -Encoding UTF8 | ConvertFrom-Json
        return [bool]($data.passed)
    } catch { return $false }
}

function Record($label, $ok, $exitCode, $report) {
    Log ("  exit={0} passed={1}" -f $exitCode, $ok)
    if (-not $ok) { $script:failures += $label }
    $script:rows += [pscustomobject]@{ stage = $label; exit = $exitCode; passed = [bool]$ok; report = $report }
}

function Run-P18($variant) {
    $label = "P18-$variant"
    Log "=== $label ==="
    $report = Join-Path $art "p18-ctl-$variant.json"
    & $sysPy (Join-Path $root 'work\p18_control.py') $variant --serial $Serial *> $null
    Record $label (($LASTEXITCODE -eq 0) -and (Read-Passed $report)) $LASTEXITCODE $report
}

function Run-Feature($label, $script, $report, $withSerial = $true) {
    Log "=== $label ==="
    $reportPath = Join-Path $art $report
    if ($withSerial) {
        & $Python (Join-Path $root ('tools\' + $script)) --serial $Serial --output $reportPath *> $null
    } else {
        & $Python (Join-Path $root ('tools\' + $script)) --output $reportPath *> $null
    }
    Record $label (($LASTEXITCODE -eq 0) -and (Read-Passed $reportPath)) $LASTEXITCODE $reportPath
}

function Run-P17($label, $script) {
    Log "=== $label ==="
    $name = ($script -replace 'check_','') -replace '\.py$',''
    $reportPath = Join-Path $art ("reg-check_" + $name + ".json")
    & $Python @((Join-Path $root ('tools\' + $script)), '--serial', $Serial, '--output', $reportPath) *> $null
    Record $label ($LASTEXITCODE -eq 0) $LASTEXITCODE $reportPath
}

# 0. 本地（无设备）：F0 doctor
Log '=== F0-doctor ==='
& $Python (Join-Path $root 'tools\nb.py') doctor --output (Join-Path $art 'nb-doctor-reg.json') *> $null
Record 'F0-doctor' ($LASTEXITCODE -eq 0) $LASTEXITCODE (Join-Path $art 'nb-doctor-reg.json')

# 1. P18 四变体（系统 python）
Run-P18 'plain_unload'
Run-P18 'native_unload'
Run-P18 'reload_after'
Run-P18 'same_method'

# 2. 内核验收 P1-core + E1..E12 + F0/F1（venv python，--serial；本地检查除外）
Run-Feature 'P1-core'       'check_p1_core.py'                'reg-p1core.json'
Run-Feature 'E1'            'check_e1_call_kernel.py'         'reg-e1.json'
Run-Feature 'E2'            'check_e2_call_trace_kernel.py'   'reg-e2.json'
Run-Feature 'E3'            'check_e3_call_scope.py'          'reg-e3.json'
Run-Feature 'E4'            'check_e4_generalization.py'      'reg-e4.json'
Run-Feature 'E5'            'check_e5_generalized_scope.py'   'reg-e5.json'
Run-Feature 'E6'            'check_e6_analysis_session.py'    'reg-e6.json'
Run-Feature 'E7'            'check_e7_analysis_campaign.py'   'reg-e7.json'
Run-Feature 'E8'            'check_e8_analysis_kernel.py'     'reg-e8.json'
Run-Feature 'E9'            'check_e9_generalization_matrix.py' 'reg-e9.json'
Run-Feature 'E10'           'check_e10_controlled_execution.py' 'reg-e10.json'
Run-Feature 'E11'           'check_e11_batch_analysis.py'     'reg-e11.json'
Run-Feature 'E12'           'check_e12_local_workbench.py'    'reg-e12.json' $false
Run-Feature 'F0-surface'    'check_nb_stable_surface.py'      'reg-f0-surface.json' $false
Run-Feature 'F1-integrity'  'check_evidence_integrity.py'     'reg-f1-integrity.json' $false

# 3. P17 九组（协议级/UI Binder/RPC 第三路径）
Run-P17 'P17-resident_handover' 'check_resident_handover.py'
Run-P17 'P17-engine_session'    'check_engine_session.py'
Run-P17 'P17-java_service'      'check_java_service.py'
Run-P17 'P17-resident_scripts'  'check_resident_scripts.py'
Run-P17 'P17-resident_native'   'check_resident_native.py'
Run-P17 'P17-resident_trace'    'check_resident_trace.py'
Run-P17 'P17-async_calls'       'check_async_calls.py'
Run-P17 'P17-phone_scripts'     'check_phone_scripts.py'

# 4. protocol 检查需要活 fixture pid（start_fixture 返回元组）
Log '=== P17-instrumentation_protocol ==='
$fixtureRaw = & $Python -c "import sys, json; sys.path.insert(0, r'$root\tools'); from fixture_control import start_fixture; pid, runtime = start_fixture(r'$Serial'); print(json.dumps({'pid': pid}))" 2>$null
$fixturePid = $null
try { $fixturePid = [int](($fixtureRaw | Select-Object -Last 1 | ConvertFrom-Json).pid) } catch { }
if ($fixturePid) {
    Log ("  fixturePid={0}" -f $fixturePid)
    $reportPath = Join-Path $art 'reg-check_instrumentation_protocol.json'
    & $Python (Join-Path $root 'tools\check_instrumentation_protocol.py') --serial $Serial --pid $fixturePid --output $reportPath *> $null
    Record 'P17-instrumentation_protocol' ($LASTEXITCODE -eq 0) $LASTEXITCODE $reportPath
} else {
    Log '  fixturePid unavailable'
    $script:failures += 'P17-instrumentation_protocol'
    $script:rows += [pscustomobject]@{ stage = 'P17-instrumentation_protocol'; exit = -1; passed = $false; report = '' }
}

Log ''
Log ('SUMMARY failures=' + $script:failures.Count)
$summary = [pscustomobject]@{
    runner   = 'tools/regression/run_regression.ps1'
    serial   = $Serial
    python   = $Python
    stages   = $script:rows
    failures = $script:failures
    allpass  = ($script:failures.Count -eq 0)
}
$summary | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $Summary -Encoding UTF8
Log ("summary written: " + $Summary)
if ($script:failures.Count -gt 0) {
    Log ('failed stages: ' + ($script:failures -join ', '))
    exit 1
}
exit 0
