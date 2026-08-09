#!/bin/bash
# ============================================================
# Loomix VTON — Full Stack Startup Script
# Starts: Redis, ComfyUI, FastAPI backend, Celery worker, Next.js frontend
# ============================================================

set -e

BASE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
BACKEND_DIR="$BASE_DIR/fastapi_backend"
FRONTEND_DIR="$BASE_DIR/frontend"
COMFYUI_DIR="/workspace/ComfyUI"
VENV="$BASE_DIR/venv"
COMFYUI_VENV="/workspace/venv"

cd "$BASE_DIR"

echo ""
echo "╔══════════════════════════════════════════╗"
echo "║        Loomix VTON — Starting Up         ║"
echo "╚══════════════════════════════════════════╝"
echo ""

# ── Kill any existing processes ──────────────────────────────
echo "→ Stopping any existing services..."
pkill -f "uvicorn api_server" 2>/dev/null || true
pkill -f "celery worker" 2>/dev/null || true
pkill -f "ComfyUI/main.py" 2>/dev/null || true
pkill -f "next dev" 2>/dev/null || true
fuser -k 8000/tcp 3000/tcp 2>/dev/null || true
sleep 2

# ── Redis ────────────────────────────────────────────────────
echo "→ Starting Redis..."
redis-server --daemonize yes --port 6379 --loglevel warning
sleep 1
redis-cli ping > /dev/null && echo "  ✅ Redis ready" || echo "  ❌ Redis failed"

# ── ComfyUI ──────────────────────────────────────────────────
echo "→ Starting ComfyUI (GPU)..."
nohup "$COMFYUI_VENV/bin/python" "$COMFYUI_DIR/main.py" \
    --listen 0.0.0.0 --port 8188 \
    > /tmp/comfyui.log 2>&1 &
echo "  ✅ ComfyUI started (PID $!) — log: /tmp/comfyui.log"

# ── FastAPI Backend ───────────────────────────────────────────
echo "→ Starting FastAPI backend..."
nohup env PYTHONPATH="$BACKEND_DIR" \
    "$VENV/bin/python" -m uvicorn api_server:app \
    --host 0.0.0.0 --port 8000 \
    > /tmp/backend.log 2>&1 &
echo "  ✅ Backend started (PID $!) — log: /tmp/backend.log"

# ── Celery Worker ─────────────────────────────────────────────
echo "→ Starting Celery worker..."
cd "$BACKEND_DIR"
nohup env PYTHONPATH="$BACKEND_DIR" \
    "$VENV/bin/celery" -A celery_app worker \
    --loglevel=info --concurrency=2 \
    > /tmp/celery.log 2>&1 &
echo "  ✅ Celery started (PID $!) — log: /tmp/celery.log"
cd "$BASE_DIR"

# ── Next.js Frontend ──────────────────────────────────────────
echo "→ Starting Next.js frontend..."
cd "$FRONTEND_DIR"
nohup npm run dev -- -H 0.0.0.0 -p 3000 \
    > /tmp/frontend.log 2>&1 &
echo "  ✅ Frontend started (PID $!) — log: /tmp/frontend.log"
cd "$BASE_DIR"

# ── Wait & Health Check ───────────────────────────────────────
echo ""
echo "→ Waiting for services to be ready..."
sleep 15

echo ""
echo "╔══════════════════════════════════════════╗"
echo "║           Service Status                 ║"
echo "╚══════════════════════════════════════════╝"

# Check each service
check_port() {
    local name=$1
    local port=$2
    if ss -tlnp 2>/dev/null | grep -q ":$port "; then
        echo "  ✅ $name (port $port)"
    else
        echo "  ❌ $name (port $port) — NOT running"
    fi
}

check_port "Redis" 6379
check_port "ComfyUI" 8188
check_port "FastAPI Backend" 8000
check_port "Next.js Frontend" 3000

echo ""

# Backend health
HEALTH=$(curl -s --max-time 5 http://localhost:8000/api/health 2>/dev/null || echo "{}")
echo "  Backend health: $HEALTH"

echo ""
echo "╔══════════════════════════════════════════╗"
echo "║              Access URLs                 ║"
echo "╚══════════════════════════════════════════╝"
echo "  Frontend:   http://0.0.0.0:3000"
echo "  API Docs:   http://0.0.0.0:8000/docs"
echo "  ComfyUI:    http://0.0.0.0:8188"
echo ""
echo "  Logs:"
echo "    tail -f /tmp/backend.log"
echo "    tail -f /tmp/celery.log"
echo "    tail -f /tmp/comfyui.log"
echo "    tail -f /tmp/frontend.log"
echo ""
echo "All services started. Use the log paths above to debug any issues."
