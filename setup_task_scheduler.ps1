# Windows Task Scheduler 自动注册脚本 (使用原生 schtasks 引擎，避免 CIM/RPC 错误)
# 用于在每个工作日（周一至周五）自动执行 A 股选股与竞价监控

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$screenerBat = Join-Path $scriptDir "run_screener.bat"
$sniperBat = Join-Path $scriptDir "run_sniper.bat"

Write-Host "=================================================" -ForegroundColor Cyan
Write-Host "  A股量化系统 - Windows 计划任务自动化配置" -ForegroundColor Cyan
Write-Host "=================================================" -ForegroundColor Cyan
Write-Host "工作目录: $scriptDir"

# 1. 注册盘后选股任务 (周一至周五 15:40)
schtasks /create /tn "AShare_Quant_Screener_1540" /tr "$screenerBat" /sc weekly /d MON,TUE,WED,THU,FRI /st 15:40 /f
if ($LASTEXITCODE -eq 0) {
    Write-Host "[√] 成功注册任务: AShare_Quant_Screener_1540 (每个交易日 15:40 执行)" -ForegroundColor Green
} else {
    Write-Host "[X] 注册 AShare_Quant_Screener_1540 失败，请检查管理员权限" -ForegroundColor Red
}

# 2. 注册早盘竞价任务 (周一至周五 09:25)
schtasks /create /tn "AShare_Quant_Sniper_0925" /tr "$sniperBat" /sc weekly /d MON,TUE,WED,THU,FRI /st 09:25 /f
if ($LASTEXITCODE -eq 0) {
    Write-Host "[√] 成功注册任务: AShare_Quant_Sniper_0925 (每个交易日 09:25 执行)" -ForegroundColor Green
} else {
    Write-Host "[X] 注册 AShare_Quant_Sniper_0925 失败，请检查管理员权限" -ForegroundColor Red
}

Write-Host "`n配置完成！可以在 Windows '任务计划程序' (taskschd.msc) 中查看或手动测试运行。" -ForegroundColor Cyan
