"""Well-known endpoints for OAuth/MCP metadata discovery."""

import os
from fastapi import APIRouter, Request
from pydantic import BaseModel
from typing import List, Optional


router = APIRouter(tags=["well-known"])


class OAuthProtectedResourceMetadata(BaseModel):
    """OAuth 2.0 Protected Resource Metadata (RFC 9728)."""
    resource: str
    authorization_servers: List[str]
    bearer_methods_supported: List[str] = ["header"]
    resource_signing_alg_values_supported: Optional[List[str]] = None
    resource_documentation: Optional[str] = None


class OAuthAuthorizationServerMetadata(BaseModel):
    """OAuth 2.0 Authorization Server Metadata (RFC 8414)."""
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    registration_endpoint: Optional[str] = None
    userinfo_endpoint: Optional[str] = None
    jwks_uri: Optional[str] = None
    scopes_supported: List[str]
    response_types_supported: List[str]
    grant_types_supported: List[str]
    token_endpoint_auth_methods_supported: List[str]
    code_challenge_methods_supported: List[str] = ["S256", "plain"]


def get_base_url(request: Request) -> str:
    """The public base URL these documents advertise.

    The configured FRONTEND_URL when it's an https address (production), so
    a request sent straight to the origin with its own X-Forwarded-Host can't
    make the OAuth metadata or the directory listing name another host
    (security review, Oct 10). Request headers only for local development."""
    from ..auth.config import auth_config
    configured = (auth_config.frontend_url or "").rstrip("/")
    if configured.startswith("https://"):
        return configured
    forwarded_proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    forwarded_host = request.headers.get("x-forwarded-host", request.url.netloc)
    return f"{forwarded_proto}://{forwarded_host}"


# RFC 9728/8414 path-suffixed variants: for a resource at /api/mcp, clients
# (Codex's rmcp among them) request /.well-known/<doc>/api/mcp FIRST and only
# fall back to the root. Before these routes existed the suffixed path fell
# through to a 200 "Not found" JSON — parsed as garbage metadata instead of
# triggering the fallback.

def _protected_resource_metadata(request: Request) -> OAuthProtectedResourceMetadata:
    base_url = get_base_url(request)
    return OAuthProtectedResourceMetadata(
        resource=f"{base_url}/api/mcp",
        authorization_servers=[base_url],
        bearer_methods_supported=["header"],
        resource_documentation=f"{base_url}/help",
    )


def _authorization_server_metadata(request: Request) -> OAuthAuthorizationServerMetadata:
    base_url = get_base_url(request)
    return OAuthAuthorizationServerMetadata(
        issuer=base_url,
        authorization_endpoint=f"{base_url}/api/auth/oauth/authorize",
        token_endpoint=f"{base_url}/api/auth/oauth/token",
        registration_endpoint=f"{base_url}/api/auth/oauth/register",
        userinfo_endpoint=f"{base_url}/api/auth/me",
        scopes_supported=["mcp:read", "mcp:tools"],
        response_types_supported=["code"],
        grant_types_supported=["authorization_code", "refresh_token", "client_credentials"],
        token_endpoint_auth_methods_supported=["none", "client_secret_post"],
    )


@router.get("/.well-known/oauth-protected-resource")
@router.get("/.well-known/oauth-protected-resource/api/mcp")
async def oauth_protected_resource(request: Request) -> OAuthProtectedResourceMetadata:
    """
    OAuth 2.0 Protected Resource Metadata.

    This endpoint tells clients how to authenticate with the MCP server.
    Required for Claude Mobile to discover auth requirements.
    """
    return _protected_resource_metadata(request)


@router.get("/.well-known/oauth-authorization-server")
@router.get("/.well-known/oauth-authorization-server/api/mcp")
async def oauth_authorization_server(request: Request) -> OAuthAuthorizationServerMetadata:
    """
    OAuth 2.0 Authorization Server Metadata.

    Describes the OAuth endpoints available for authentication.
    """
    return _authorization_server_metadata(request)


# Directory listing (HUD-23): what the Claude and ChatGPT connector
# directories, the MCP Registry, Smithery and Glama read about the server. The
# words are Product Marketing's; the URLs are built from the request so a
# staging host describes itself.
DIRECTORY_NAME = "Autome"
DIRECTORY_SHORT = "Your workouts, sleep, food, labs and genome in one place your AI can read."
DIRECTORY_LONG = (
    "Autome keeps your health data in one private database and lets your AI read it: "
    "workouts and sleep from Oura and Apple Health, weight and blood pressure from Withings, "
    "your food log, every blood test you upload, and your genome. Ask questions across sources, "
    "like how your HRV changed when your ferritin dropped, or how your protein intake relates to "
    "your training. Each person's AI reads only their own data. Nothing is sold or used to train AI."
)


@router.get("/.well-known/mcp.json")
async def mcp_directory_metadata(request: Request) -> dict:
    base = get_base_url(request)
    return {
        "name": DIRECTORY_NAME,
        "description": DIRECTORY_SHORT,
        "long_description": DIRECTORY_LONG,
        "category": "Health & Fitness",
        "url": f"{base}/api/mcp",
        "transport": "streamable-http",
        "authentication": {
            "type": "oauth2",
            "authorization_server_metadata": f"{base}/.well-known/oauth-authorization-server",
            "dynamic_client_registration": True,
        },
        "icon": f"{base}/favicon.svg",
        "homepage": base,
        "privacy_policy_url": f"{base}/privacy",
        "terms_of_service_url": f"{base}/terms",
        "onboarding_url": f"{base}/waitlist",
        "contact": os.getenv("SUPPORT_EMAIL", "support@example.com"),
    }


@router.get("/.well-known/openid-configuration")
async def openid_configuration(request: Request) -> OAuthAuthorizationServerMetadata:
    """Some clients probe the OIDC discovery path; serve the same document."""
    return _authorization_server_metadata(request)
