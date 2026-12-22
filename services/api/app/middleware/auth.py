"""Authentication middleware 鈥?extracts and verifies JWT from Authorization header."""
from fastapi import Request, HTTPException, status
from fastapi.responses import JSONResponse
from app.config import settings
from jose import jwt, JWTError

# Paths that don't require authentication
PUBLIC_PATHS = {"/api/health/ready", "/api/analytics/login", "/api/analytics/visit", "/api/auth/guest", "/api/auth/login", "/api/auth/register", "/api/health", "/docs", "/openapi.json", "/redoc"}


async def auth_middleware(request: Request, call_next):
    # Allow public paths
    if request.url.path in PUBLIC_PATHS or request.url.path.startswith("/api/digest") or not request.url.path.startswith("/api/") or request.url.path.startswith("/docs") or request.url.path.startswith("/openapi"):
        return await call_next(request)

    # Allow OPTIONS (CORS preflight)
    if request.method == "OPTIONS":
        return await call_next(request)

    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        return JSONResponse(status_code=status.HTTP_401_UNAUTHORIZED, content={"detail": "Missing or invalid token"})

    token = auth_header.split(" ", 1)[1]
    try:
        payload = jwt.decode(token, settings.secret_key, algorithms=[settings.jwt_algorithm])
        scope = payload.get("scope")
        if scope in {"monitor", "monitor_admin", "monitor_viewer", "monitor_manager"}:
            read = request.method == "GET" and request.url.path in {
                "/api/analytics/monitor", "/api/analytics/summary", "/api/analytics/history",
                "/api/analytics/monitor/live"
            }
            manage = scope in {"monitor_admin", "monitor_manager"} and request.url.path == "/api/analytics/viewers"
            if not (read or manage):
                return JSONResponse(status_code=403, content={"detail": "Monitoring token only"})
        request.state.monitor_scope = scope
        request.state.expires_at = payload.get("exp")
        request.state.monitor_revision = payload.get("revision")
        request.state.user_id = payload.get("sub")
        request.state.user_email = payload.get("email")
    except JWTError:
        return JSONResponse(status_code=status.HTTP_401_UNAUTHORIZED, content={"detail": "Token is invalid or expired"})

    return await call_next(request)
