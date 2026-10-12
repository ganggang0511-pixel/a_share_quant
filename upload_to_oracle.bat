@echo off
chcp 65001 >nul
echo ========================================================
echo [A股量化系统] 正在同步代码至甲骨文云 (141.147.169.115:8687)
echo ========================================================

rem 默认使用检测到的甲骨文云密钥 ssh-key-2026-08-12.key
set KEY_PATH=%USERPROFILE%\.ssh\ssh-key-2026-08-12.key

if not exist "%KEY_PATH%" (
    echo [提示] 未找到默认密钥 %KEY_PATH%，请在脚本中确认您的私钥路径。
)

scp -P 8687 -i "%KEY_PATH%" -r "C:\Users\gangg\.gemini\antigravity\scratch\a_share_quant" root@141.147.169.115:~/a_share_quant

if %ERRORLEVEL% equ 0 (
    echo.
    echo ========================================================
    echo [√] 上传成功！请在终端登录甲骨文云：
    echo     ssh -p 8687 -i "%KEY_PATH%" root@141.147.169.115
    echo 登录后执行：
    echo     cd ~/a_share_quant ^&^& chmod +x deploy_linux.sh ^&^& ./deploy_linux.sh
    echo ========================================================
) else (
    echo [X] 上传失败，错误码: %ERRORLEVEL%
)

pause
