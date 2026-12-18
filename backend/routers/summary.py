"""The one-page summary to take to the doctor (HUD-40).

GET only, the signed-in person's own rows only, and only to their own app
session (require_account_owner, as for the account export). Nothing is stored and
nothing is shared: the page is printed or saved from the browser. A link
someone else could open is a separate change with its own security review.
"""

from fastapi import APIRouter, Depends

from ..auth.dependencies import User
from ..database import get_db_context
from .account import require_account_owner
from ..services import doctor_summary
from ..utils.day import today_for

router = APIRouter(prefix="/api/summary", tags=["summary"])


@router.get("/doctor")
def get_doctor_summary(user: User = Depends(require_account_owner)):
    """Flagged labs with recent values, medications and supplements as
    listed, PharmCAT calls with evidence levels, and 30-day sleep and
    activity averages. APOE follows the person's preference (HUD-66).

    The person's own web session or iOS app token only: a connector or MCP
    token is refused (403), since this page is the person's, not their AI's."""
    with get_db_context() as conn:
        return doctor_summary.build(conn, user.user_id, today_for(conn, user.user_id))
