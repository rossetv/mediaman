"""User-management routes package, assembled from .crud (list, create, delete, unlock),
.sessions, .passwords, .reauth, .notifications (a person's own email choices), .email_change
(the link that confirms a person's new address), .person (an admin's page of one person) and
.rate_limits (all RateLimiter instances).

The combined router is exported here.
"""

from __future__ import annotations

from fastapi import APIRouter

from mediaman.web.routes.users.crud import router as _crud_router
from mediaman.web.routes.users.email_change import router as _email_change_router
from mediaman.web.routes.users.notifications import router as _notifications_router
from mediaman.web.routes.users.passwords import router as _passwords_router
from mediaman.web.routes.users.person import router as _person_router
from mediaman.web.routes.users.reauth import router as _reauth_router
from mediaman.web.routes.users.sessions import router as _sessions_router

router = APIRouter()
router.include_router(_crud_router)
router.include_router(_sessions_router)
router.include_router(_passwords_router)
router.include_router(_reauth_router)
router.include_router(_notifications_router)
router.include_router(_email_change_router)
router.include_router(_person_router)

__all__ = ["router"]
