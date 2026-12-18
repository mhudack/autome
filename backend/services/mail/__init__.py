"""Transactional email through an outbox (HUD-55). Policy: CLAUDE.md, "Email".

    from backend.services import mail
    mail.enqueue(conn, "waitlist_approved", address, dedupe_key=f"approval:{id}")
    conn.commit()
    mail.kick_after_commit()

Named `mail`, not `email`: a test script run from backend/services/ has that
directory first on sys.path, and a package called `email` there would shadow
the standard library's (which httpx and http.client import).

Modules: kinds (what can be sent), render (templates), outbox (enqueue and
the post-commit kick), dispatcher (sending), providers (Cloudflare, console),
events (bounces and complaints from the Cloudflare queue), retention
(the daily clean-up of bodies, old rows and event payloads), forget
(deleting one person's email records on request).
"""

from .kinds import KINDS  # noqa: F401
from .forget import forget_address  # noqa: F401
from .outbox import enqueue, kick_after_commit  # noqa: F401
