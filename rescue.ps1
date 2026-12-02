# -*- coding: utf-8 -*-
<#
小可批量打印助手 —— 急救与诊断（双击「急救_诊断.bat」运行（本文件叫 rescue.ps1，中文名容易被 cmd 代码页搞乱））

什么时候用它：
  · 双击程序"没反应"、窗口一直不出来；
  · 程序删不掉 / 文件夹删不掉（说明还有进程占着文件）；
  · 想让我看看到底卡在哪一步。

它做的事（都很安全）：
  1. 先结束还在后台挂着的「小可批量打印助手」进程 —— 这一步通常就能让文件夹删得掉；
  2. 采集现场：系统临时目录、程序目录能不能写、文件有没有被 Windows"锁定"标记、
     错误日志 / 启动.txt / 启动卡住_堆栈.txt 的最后几行、Windows 事件日志里的程序报错、装的杀毒软件；
  3. 再启动一次程序，盯着看 25 秒：出窗口了？还是进程在但不出窗口（空转）？还是直接退出？
  4. 全部写进脚本旁边的「诊断报告.txt」并打开，把这个文件发给我即可。

只结束名字是「小可批量打印助手.exe」的进程，不动别的程序，也不删任何文件。
加 -NoOpen 参数则不全屏打开记事本（自动化用）。
#>
param([switch]$NoOpen)

$ErrorActionPreference = "SilentlyContinue"
# 控制台按 UTF-8 输出，配合 .bat 里的 chcp 65001，中文才不会花
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
$ProgressPreference = "SilentlyContinue"
$exeName = "小可批量打印助手"
$out = Join-Path $PSScriptRoot "诊断报告.txt"
$lines = New-Object System.Collections.Generic.List[string]

function Say($text) {
    Write-Host $text
    $lines.Add([string]$text)
}

Say "=============================================================="
Say " 小可批量打印助手 · 急救与诊断"
Say " 时间：$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')   电脑：$env:COMPUTERNAME   用户：$env:USERNAME"
Say "=============================================================="

# ---------------------------------------------------------------- 1. 先结束挂着的进程
Say ""
Say "【1】还在运行的进程（这些就是「删不掉」的原因）"
$procs = Get-Process -Name $exeName -ErrorAction SilentlyContinue
if (-not $procs) {
    Say "  没有正在运行的实例"
} else {
    $a = @{}
    foreach ($p in $procs) {
        $a[$p.Id] = $p.TotalProcessorTime.TotalSeconds
        $title = if ($p.MainWindowTitle) { $p.MainWindowTitle } else { "（没有窗口 = 卡在启动过程里）" }
        Say ("  pid={0}  启动于 {1}  线程 {2}  已耗 CPU {3:N0} 秒  窗口：{4}" -f `
             $p.Id, $p.StartTime, $p.Threads.Count, $p.TotalProcessorTime.TotalSeconds, $title)
    }
    Start-Sleep -Milliseconds 800
    foreach ($p in $procs) {
        $now = (Get-Process -Id $p.Id -ErrorAction SilentlyContinue).TotalProcessorTime.TotalSeconds
        if ($now -ne $null -and ($now - $a[$p.Id]) -gt 0.5) {
            Say ("     ↑ pid={0} 还在持续吃 CPU：这是**空转**（死循环），不是单纯「等响应」" -f $p.Id)
        }
    }
    Say "  -> 现在把它们结束掉，好让文件能删、也能干净地重来一次"
    foreach ($p in $procs) {
        Stop-Process -Id $p.Id -Force
        Say ("     已结束 pid={0}" -f $p.Id)
    }
    Start-Sleep -Seconds 2
    $left = @(Get-Process -Name $exeName -ErrorAction SilentlyContinue)
    Say ("  结束之后还在的：{0}" -f $(if ($left.Count) { ($left | ForEach-Object { $_.Id }) -join "," } else { "无" }))
}

# ---------------------------------------------------------------- 2. 找程序（只找几个常见位置，别全盘递归）
Say ""
Say "【2】找到的程序"
$exe = $null
$cands = @()
foreach ($d in @($PSScriptRoot, (Join-Path $PSScriptRoot "小可批量打印助手"),
                 "$env:USERPROFILE\Desktop", "$env:LOCALAPPDATA\Programs\XiaoKeBatchPrint")) {
    if (Test-Path $d) {
        $cands += Get-ChildItem -Path $d -Filter "$exeName.exe" -Depth 1 -ErrorAction SilentlyContinue
    }
}
$uniq = $cands | Sort-Object FullName -Unique
if (-not $uniq) {
    Say "  没找到 $exeName.exe（把本脚本放到程序文件夹里再运行一次）"
} else {
    foreach ($e in $uniq) {
        Say ("  {0}   （{1:N1} MB，改于 {2}）" -f $e.FullName, ($e.Length / 1MB), $e.LastWriteTime)
    }
    $exe = $uniq[0]
}

# ---------------------------------------------------------------- 3. 环境与日志
Say ""
Say "【3】环境"
Say "  TMP  = $env:TMP"
Say "  TEMP = $env:TEMP"
if ($exe) {
    $dir = $exe.DirectoryName
    Say "  程序目录 = $dir"
    try {
        $probe = Join-Path $dir "_写测试.tmp"
        Set-Content -Path $probe -Value "x" -ErrorAction Stop
        Remove-Item $probe -Force
        Say "  程序目录可写 = 可以"
    } catch { Say "  程序目录可写 = 不可以（$($_.Exception.Message)）" }
    $zone = Get-Item -Path $exe.FullName -Stream Zone.Identifier -ErrorAction SilentlyContinue
    if ($zone) {
        Unblock-File -Path $exe.FullName -ErrorAction SilentlyContinue
        Say "  Windows 锁定标记 = 有（下载来的文件会被 SmartScreen 拦；已尝试解除）"
    } else { Say "  Windows 锁定标记 = 没有" }
    $logDir = Join-Path $dir "data\logs"
    foreach ($f in @("启动卡住_堆栈.txt", "启动.txt", "错误日志.txt")) {
        $p = Join-Path $logDir $f
        if (Test-Path $p) {
            Say ""
            Say "  ---- $f（最后 10 行）----"
            Get-Content $p -Tail 10 -Encoding UTF8 | ForEach-Object { Say "    $_" }
        }
    }
}

# ---------------------------------------------------------------- 4. 杀毒软件 / 事件日志
Say ""
Say "【4】安全软件（有时是它把 exe 拦住/锁住）"
try {
    $av = Get-CimInstance -Namespace root\SecurityCenter2 -ClassName AntiVirusProduct -ErrorAction Stop
    if ($av) { foreach ($x in $av) { Say ("  {0}（状态码 {1}）" -f $x.displayName, $x.productState) } }
    else { Say "  没读到" }
} catch { Say "  读不到（权限或没装第三方杀毒）" }

Say ""
Say "【5】Windows 事件日志里跟本程序有关的报错（最近 6 条）"
try {
    $ev = Get-WinEvent -LogName Application -MaxEvents 200 -ErrorAction Stop |
          Where-Object { $_.Message -like "*$exeName*" } | Select-Object -First 6
    if ($ev) {
        foreach ($e in $ev) { Say ("  [{0}] {1}" -f $e.TimeCreated, (($e.Message -replace "`r?`n", " ")).Substring(0, [Math]::Min(180, $e.Message.Length))) }
    } else { Say "  没有相关记录" }
} catch { Say "  读不到事件日志：$($_.Exception.Message)" }

# ---------------------------------------------------------------- 6. 再启动一次，盯着看
if ($exe) {
    Say ""
    Say "【6】重新启动一次，盯 25 秒（出窗口？空转不出？还是退出？）"
    $p = Start-Process -FilePath $exe.FullName -WorkingDirectory $exe.DirectoryName -PassThru `
                       -RedirectStandardOutput (Join-Path $env:TEMP "_bp_out.txt") `
                       -RedirectStandardError (Join-Path $env:TEMP "_bp_err.txt")
    Say ("  已启动 pid={0}，等 25 秒…" -f $p.Id)
    $win = $false
    $cpu0 = $p.TotalProcessorTime.TotalSeconds
    for ($i = 1; $i -le 25; $i++) {
        Start-Sleep -Seconds 1
        $cur = Get-Process -Id $p.Id -ErrorAction SilentlyContinue
        if (-not $cur) { Say ("  第 {0} 秒：进程已退出（属于「启动即失败」，看上面错误日志）" -f $i); break }
        if ($cur.MainWindowTitle) { Say ("  ✅ 第 {0} 秒出现窗口：{1}" -f $i, $cur.MainWindowTitle); $win = $true; break }
        if (($i % 5) -eq 0) {
            $d = $cur.TotalProcessorTime.TotalSeconds - $cpu0
            Say ("  第 {0} 秒：还没有窗口，累计吃 CPU {1:N1} 秒 {2}" -f $i, $d, $(if ($d / $i -gt 0.5) { "← 在空转" } else { "" }))
        }
    }
    $cur = Get-Process -Id $p.Id -ErrorAction SilentlyContinue
    if ($cur -and -not $win) {
        Say ("  ❌ 25 秒没有窗口但进程还在（耗 CPU {0:N0} 秒）—— 启动过程空转" -f $cur.TotalProcessorTime.TotalSeconds)
        Say "     看上面【3】里「启动卡住_堆栈.txt」的最后一段：那是程序自己抓的调用栈，"
        Say "     里面会指出正在执行哪一行 —— 把这份报告发我就能定位。"
    }
    $crumb = Join-Path $exe.DirectoryName "data\logs\启动.txt"
    if (Test-Path $crumb) {
        Say ""
        Say "  ---- 本次启动的「启动.txt」（最后 8 行）----"
        Get-Content $crumb -Tail 8 -Encoding UTF8 | ForEach-Object { Say "    $_" }
    }
    Get-Process -Name $exeName -ErrorAction SilentlyContinue | Stop-Process -Force
    Say "  （已把这次启动的进程结束掉，方便你直接删文件夹）"
}

Say ""
Say "=============================================================="
Say " 报告结束。把同目录下的「诊断报告.txt」发给开发者即可。"
Say "=============================================================="

$lines | Out-File -FilePath $out -Encoding UTF8
Write-Host ""
Write-Host "报告已保存：$out" -ForegroundColor Green
if (-not $NoOpen) { Start-Process notepad.exe $out }
