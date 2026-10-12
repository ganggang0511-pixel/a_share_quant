@echo off
chcp 65001 >nul
cd /d "%~dp0"

if "%1"=="sniper" (
    call run_sniper.bat
) else if "%1"=="screener" (
    call run_screener.bat
) else (
    echo [提示] 未指定参数，支持: run_daily.bat screener 或 run_daily.bat sniper
    echo [提示] 正在执行默认流程: screener -> sniper
    python run_all.py screener
    python run_all.py sniper
)
