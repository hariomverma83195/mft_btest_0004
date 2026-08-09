@echo off

cd /d "%~dp0.."

call .\venv\Scripts\activate.bat || exit /b

echo Starting FastAPI Server for IDM-VTON...
echo.
echo Frontend UI:       http://localhost:8000
echo API Documentation: http://localhost:8000/docs
echo Health Check:      http://localhost:8000/api/health
echo.
echo Load mode is controlled by MODEL_LOAD_MODE in fastapi_backend\.env
echo   fp16  ^>= 16 GB VRAM  (AWS default, full quality)
echo   bf16  ^>= 16 GB VRAM  (A100 / H100 - best option on those GPUs)
echo   8bit  ^>= 10 GB VRAM
echo   4bit  ^>=  8 GB VRAM  (original local mode)
echo.

set HF_HUB_ENABLE_HF_TRANSFER=1
set PYTHONWARNINGS=ignore
set HF_HOME=%~dp0..\hf_cache

cd fastapi_backend
python -m uvicorn api_server:app --host 0.0.0.0 --port 8000 --reload

pause
