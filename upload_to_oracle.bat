@echo off
chcp 65001 >nul
echo ========================================================
echo [A股量化系统] 正在同步代码至云端服务器
echo ========================================================

if "%ORACLE_HOST%"=="" (
    echo [错误] 缺少环境变量 ORACLE_HOST，请先配置云服务器 IP。
    exit /b 1
)
if "%ORACLE_PORT%"=="" (
    echo [错误] 缺少环境变量 ORACLE_PORT，请先配置 SSH 端口。
    exit /b 1
)
if "%ORACLE_USER%"=="" (
    echo [错误] 缺少环境变量 ORACLE_USER，请先配置登录用户名。
    exit /b 1
)
if "%ORACLE_KEY_PATH%"=="" (
    echo [错误] 缺少环境变量 ORACLE_KEY_PATH，请先配置 SSH 私钥路径。
    exit /b 1
)

if not exist "%ORACLE_KEY_PATH%" (
    echo [错误] 未找到指定私钥文件: %ORACLE_KEY_PATH%
    exit /b 1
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
