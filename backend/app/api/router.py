"""汇总所有 API 路由。"""
from __future__ import annotations

from fastapi import APIRouter

from app.api.routes import admin, auth, chat, departments, documents, feedback, gov12345, gov12345_policy, health, internal, memory

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(auth.router)
api_router.include_router(chat.router)
api_router.include_router(documents.router)
api_router.include_router(departments.router)
api_router.include_router(feedback.router)
api_router.include_router(admin.router)
api_router.include_router(internal.router)
api_router.include_router(memory.router)
api_router.include_router(gov12345.router)
api_router.include_router(gov12345_policy.router)

# 健康检查不挂 v1 前缀
root_router = APIRouter()
root_router.include_router(health.router)
