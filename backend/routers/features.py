"""Which feature flags are on for the person asking.

The web app reads this rather than asking PostHog itself: the server is what
refuses the API behind a flag (`require_feature`), so it's also the one place
that decides whether to show the page. See services/analytics.py.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException
from starlette.concurrency import run_in_threadpool

from ..auth.config import auth_config
from ..auth.dependencies import require_auth, User
from ..services.analytics import MIKE_ONLY, ORDER_GENOME, feature_enabled, id_for_user

router = APIRouter(prefix="/api/me", tags=["features"])


async def _on(user: User, key: str) -> bool:
    return await run_in_threadpool(
        feature_enabled, user.user_id, key, is_operator=auth_config.is_operator(user.email))


def order_genome_enabled(user: User) -> bool:
    """Synchronous check for whether hosted genome ordering is enabled for `user`."""
    return feature_enabled(user.user_id, ORDER_GENOME, is_operator=auth_config.is_operator(user.email))


def require_feature(key: str):
    """A dependency: 404 unless `key` is on for this person. 404, not 403, so
    the route doesn't confirm it exists to someone it's hidden from."""
    async def dep(user: User = Depends(require_auth)) -> User:
        if not await _on(user, key):
            raise HTTPException(status_code=404, detail="Not found")
        return user
    return dep


@router.get("/features")
async def my_features(user: User = Depends(require_auth)):
    mike_only, order_genome = await asyncio.gather(
        _on(user, MIKE_ONLY),
        _on(user, ORDER_GENOME),
    )
    return {
        "mike_only": mike_only,
        "order_genome": order_genome,
    }


@router.get("/analytics-id")
async def my_analytics_id(user: User = Depends(require_auth)):
    """The id the app identifies this person with in PostHog (HUD-125): a
    random value on their account, never their address or name. Null when
    there is none to be had; the app then stays anonymous."""
    return {"analytics_id": await run_in_threadpool(id_for_user, user.user_id)}
