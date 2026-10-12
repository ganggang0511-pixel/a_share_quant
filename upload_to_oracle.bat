@echo off
chcp 65001 >nul
echo ========================================================
echo [A股量化系统] 正在同步代码至云端服务器
echo ========================================================

if "%ORACLE_HOST%"=="" set ORACLE_HOST=141.147.169.115
if "%ORACLE_PORT%"=="" set ORACLE_PORT=8687
if "%ORACLE_USER%"=="" set ORACLE_USER=root
if "%ORACLE_KEY_PATH%"=="" set ORACLE_KEY_PATH=%USERPROFILE%\.ssh\ssh-key-2026-08-12.key

if not exist "%ORACLE_KEY_PATH%" (
    echo [提示] 未找到指定私钥 %ORACLE_KEY_PATH%，请在 .env 或脚本中确认您的私钥路径。
)

scp -P %ORACLE_PORT% -o StrictHostKeyChecking=accept-new -i "%ORACLE_KEY_PATH%" -r "%~dp0." %ORACLE_USER%@%ORACLE_HOST%:~/a_share_quant

if %ERRORLEVEL% equ 0 (
    echo.
    echo ========================================================
    echo [√] 上传成功！登录命令：
    echo     ssh -p %ORACLE_PORT% -i "%ORACLE_KEY_PATH%" %ORACLE_USER%@%ORACLE_HOST%
    echo ========================================================
) else (
    echo [X] 上传失败，错误码: %ERRORLEVEL%
)

pause
