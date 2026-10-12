@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ========================================================
echo [A股量化狙击系统] 集合竞价决断 (T日 09:24:20 ~ 09:25:30)
echo ========================================================
python run_all.py sniper
set EXIT_CODE=%ERRORLEVEL%
if %EXIT_CODE% NEQ 0 (
    echo [错误] 竞价决断执行异常，退出码: %EXIT_CODE%
) else (
    echo [完成] 竞价排名计算完毕，已持久化至 data/trade/ 与 logs/。
)

rem 避免计划任务挂起：15秒后自动关闭窗口，也可手动按键立即退出
timeout /t 15 >nul
exit /b %EXIT_CODE%
