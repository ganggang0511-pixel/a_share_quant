@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ========================================================
echo [A股量化狙击系统] 盘后选股池构建 (T-1 15:35 - 16:30)
echo ========================================================
python run_all.py screener
if %ERRORLEVEL% NEQ 0 (
    echo [错误] 选股流程执行异常，错误码: %ERRORLEVEL%
) else (
    echo [完成] 股票池已更新并持久化至 src/data/pool/
)

rem 避免计划任务挂起：10秒后自动关闭窗口，也可手动按键立即退出
timeout /t 10 >nul
