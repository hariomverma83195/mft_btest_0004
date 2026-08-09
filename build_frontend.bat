@echo off
REM TEAM_003: Build the Next.js frontend and copy to FastAPI static dir.
echo Building Next.js frontend...
cd /d "%~dp0..\frontend"
call npm run build
if %errorlevel% neq 0 (
    echo Build failed!
    exit /b 1
)

echo Copying build output to FastAPI static dir...
xcopy /E /Y /Q "out\*" "..\fastapi_backend\static\"

echo Done. Frontend is ready at http://localhost:8000
