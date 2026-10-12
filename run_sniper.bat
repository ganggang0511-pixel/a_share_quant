@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ========================================================
echo [A股量化狙击系统] 集合竞价决断 (T日 09:25:05)
echo ========================================================
python run_all.py sniper 2>&1 | powershell -Command "$input | Tee-Object -FilePath 'sniper_cron.log' -Append"
if %ERRORLEVEL% NEQ 0 (
    echo [错误] 竞价决断执行异常，错误码: %ERRORLEVEL%
) else (
    echo [完成] 竞价排名计算完毕，已持久化至 sniper_cron.log 及 data/trade/。
)

rem 避免计划任务挂起：15秒后自动关闭窗口，也可手动按键立即退出
timeout /t 15 >nul
