import os
import time
from typing import Callable, Dict, List

from fastapi import FastAPI, Request, HTTPException, Depends, status
from fastapi.security import APIKeyHeader

# Load configuration (the project's cfg module reads .env)
from src import cfg

# Ensure API secret key is set
API_SECRET_KEY = os.getenv("API_SECRET_KEY") or cfg.get("API_SECRET_KEY")
if not API_SECRET_KEY:
    raise RuntimeError("API_SECRET_KEY must be set in environment or .env for API authentication.")

# Authentication dependency (expects "Bearer <token>" or raw token in Authorization header)
api_key_header = APIKeyHeader(name="Authorization", auto_error=False)

async def verify_api_auth(api_key: str = Depends(api_key_header)):
    if not api_key:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing API key.")
    token = api_key.split(" ")[-1]
    if token != API_SECRET_KEY:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API key.")
    return True

# Simple in‑memory rate limiter (per client IP)
# Default 100 requests per minute – can be overridden via env or .env: API_RATE_LIMIT_PER_MIN
RATE_LIMIT = int(os.getenv("API_RATE_LIMIT_PER_MIN") or cfg.get("API_RATE_LIMIT_PER_MIN", 100))
_WINDOW_SECONDS = 60
_ip_request_log: Dict[str, List[float]] = {}

async def rate_limiter(request: Request, call_next: Callable):
    client_ip = request.client.host if request.client else "unknown"
    now = time.time()
    timestamps = _ip_request_log.get(client_ip, [])
    # Keep only timestamps within the sliding window
    timestamps = [t for t in timestamps if now - t < _WINDOW_SECONDS]
    if len(timestamps) >= RATE_LIMIT:
        raise HTTPException(status_code=429, detail="Rate limit exceeded. Try again later.")
    timestamps.append(now)
    _ip_request_log[client_ip] = timestamps
    response = await call_next(request)
    return response

app = FastAPI()
app.middleware("http")(rate_limiter)

# ------------------- Endpoints -------------------

@app.get("/health", dependencies=[Depends(verify_api_auth)])
async def health_check():
    return {"status": "ok"}

# Placeholder routes – replace with real business logic later
@app.get("/sniper", dependencies=[Depends(verify_api_auth)])
async def sniper_endpoint():
    return {"msg": "sniper endpoint placeholder"}

@app.get("/screener", dependencies=[Depends(verify_api_auth)])
async def screener_endpoint():
    return {"msg": "screener endpoint placeholder"}

# Add additional routes as needed, all should include the verify_api_auth dependency.
