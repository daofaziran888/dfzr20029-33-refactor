"""对外诊断移交子系统：受众隔离的协作包、单轮单份私有凭据与授权实时校验。"""
from app.handoff.router import router, support_router

__all__ = ["router", "support_router"]
