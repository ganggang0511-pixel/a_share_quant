@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ========================================================
echo [A股量化系统] 盘后选股与池子构建 (T-1日 15:40)
echo ========================================================
python run_all.py screener
set EXIT_CODE=%ERRORLEVEL%
if %EXIT_CODE% NEQ 0 (
    echo [错误] 选股流程执行异常，退出码: %EXIT_CODE%
) else (
    echo [完成] 选股完成，候选池已落地并归档。
)

timeout /t 15 >nul
exit /b %EXIT_CODE%
