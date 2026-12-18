"""Google OAuth client for authentication."""

import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional
from dataclasses import dataclass

import httpx
from authlib.integrations.httpx_client import AsyncOAuth2Client

from .config import auth_config
from ..database import get_db, get_db_context, purge_expired_oauth_states
from ..services import db_context


@dataclass
class GoogleUser:
    """User info from Google OAuth."""
    email: str
    name: str
    picture: str
    google_id: str


class GoogleOAuth:
    """Google OAuth 2.0 client."""

    AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
    TOKEN_URL = "https://oauth2.googleapis.com/token"
    USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"

    def __init__(self):
        self.client_id = auth_config.google_client_id
        self.client_secret = auth_config.google_client_secret
        self.redirect_uri = auth_config.google_redirect_uri

    def get_authorization_url(self, state: str, choose_account: bool = False) -> str:
        """Generate Google OAuth authorization URL. `choose_account` makes
        Google show its account chooser instead of reusing the signed-in
        account — "Use a different Google account" on the waitlist (HUD-54)."""
        client = AsyncOAuth2Client(
            client_id=self.client_id,
            redirect_uri=self.redirect_uri,
        )
        extra = {"prompt": "select_account"} if choose_account else {}
        url, _ = client.create_authorization_url(
            self.AUTHORIZE_URL,
            state=state,
            scope="openid email profile",
            **extra,
        )
        return url

    async def exchange_code(self, code: str) -> dict:
        """Exchange authorization code for tokens."""
        async with httpx.AsyncClient() as client:
            response = await client.post(
                self.TOKEN_URL,
                data={
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "code": code,
                    "grant_type": "authorization_code",
                    "redirect_uri": self.redirect_uri,
                },
            )
            response.raise_for_status()
            return response.json()

    async def get_user_info(self, access_token: str) -> GoogleUser:
        """Get user info from Google using access token."""
        async with httpx.AsyncClient() as client:
            response = await client.get(
                self.USERINFO_URL,
                headers={"Authorization": f"Bearer {access_token}"},
            )
            response.raise_for_status()
            data = response.json()

            # Only an explicit false refuses: the field going missing from
            # Google's response mustn't lock everyone out (HUD-468).
            if data.get("verified_email") is False:
                raise ValueError("Google says this address isn't verified")

            return GoogleUser(
                email=data["email"],
                name=data.get("name", data["email"]),
                picture=data.get("picture", ""),
                google_id=data["id"],
            )

    @staticmethod
    def generate_state() -> str:
        """Generate a random state parameter for CSRF protection."""
        return secrets.token_urlsafe(32)

    @staticmethod
    def store_state(state: str, params: Optional[str] = None) -> None:
        """Store OAuth state in database for validation. `params` (JSON) rides
        along for the callback — an invite code carried through sign-in."""
        with db_context.auth_bound(key=("oauth_states", state), source="minted"), get_db_context() as conn:
            expires_at = datetime.now(timezone.utc) + timedelta(minutes=10)
            purge_expired_oauth_states(conn)
            conn.execute(
                "INSERT INTO oauth_states (state, expires_at, flow, params) "
                "VALUES (?, ?, 'google', ?) "
                "ON CONFLICT (state) DO UPDATE SET expires_at = EXCLUDED.expires_at, "
                "flow = EXCLUDED.flow, params = EXCLUDED.params",
                (state, expires_at, params)
            )
            conn.commit()

    @staticmethod
    def validate_state(state: str) -> bool:
        """Validate and consume OAuth state."""
        with db_context.auth_bound(key=("oauth_states", state), source="presented"), get_db_context() as conn:
            row = conn.execute(
                "SELECT expires_at FROM oauth_states "
                "WHERE state = ? AND flow = 'google'",
                (state,)
            ).fetchone()

            if not row:
                return False

            # Delete the state (one-time use)
            conn.execute("DELETE FROM oauth_states WHERE state = ?", (state,))
            conn.commit()

            # Check if expired
            return datetime.now(timezone.utc) < row["expires_at"]


# Global instance
google_oauth = GoogleOAuth()
