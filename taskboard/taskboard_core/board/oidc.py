from __future__ import annotations

import ipaddress
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, Iterable, Optional, Tuple

from .access import Access
from .board import Caller
from .errors import BoardError

GITHUB_ISSUER = "https://token.actions.githubusercontent.com"
VERCEL_ISSUER = re.compile(r"^https://oidc\.vercel\.com(?:/[a-z0-9-]+)?$")
PRIVATE_SUFFIX = re.compile(r"\.(localhost|local|internal|home|lan|corp|intranet)$")
DISCOVERY_TIMEOUT_S = 5
JWKS_TTL_S = 3600
CACHE_MAX = 100
ALGORITHMS = ["RS256", "RS384", "RS512", "ES256", "ES384", "ES512", "PS256", "EdDSA"]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


NO_REDIRECT = urllib.request.build_opener(NoRedirect)


def private_host(host: str) -> bool:
    """Whether `host` is on a local or private network rather than the public internet."""
    name = (host or "").lower().rstrip(".")
    if not name or name.startswith("[") or name == "localhost" or "." not in name:
        return True
    try:
        ip = ipaddress.ip_address(name)
        return not ip.is_global
    except ValueError:
        pass
    if name.isdigit() or re.match(r"^\d+(\.\d+){3}$", name):
        return True
    return bool(PRIVATE_SUFFIX.search(name))


def issuer_name(iss: str) -> str:
    parsed = urllib.parse.urlsplit(iss)
    path = parsed.path.rstrip("/")
    return f"{parsed.hostname}{path}" if path else (parsed.hostname or iss)


def sub_prefix(value: str) -> Optional[str]:
    """`project_path:acme/api:` for `project_path:acme/api:*`, or None when `value` matches exactly."""
    if not value.endswith("*"):
        return None
    prefix = value[:-1]
    return prefix if len(prefix) >= 2 and prefix[-1] in ":/" and "*" not in prefix else None


def check_issuer(issuer: str) -> None:
    """Validate an OIDC issuer URL: https on the public internet, no query, fragment, or credentials."""
    if not isinstance(issuer, str) or not issuer:
        raise BoardError(400, "invalid_grant", "an oidc principal's issuer is an https URL")
    if VERCEL_ISSUER.match(issuer):
        raise BoardError(400, "invalid_grant", "name Vercel's deployments as a project or all-projects, not as an oidc issuer")
    if issuer == GITHUB_ISSUER:
        raise BoardError(400, "invalid_grant", "name GitHub Actions runs as a github principal, not as an oidc issuer")
    parsed = urllib.parse.urlsplit(issuer)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.query or parsed.fragment
            or parsed.username or parsed.password):
        raise BoardError(400, "invalid_grant", f"an oidc principal's issuer is an https URL with no query or credentials, got {issuer}")
    if private_host(parsed.hostname):
        raise BoardError(400, "invalid_grant", f"an oidc principal's issuer is on the internet, not {parsed.hostname}")


def looks_like_jwt(token: str) -> bool:
    parts = token.split(".")
    return len(parts) == 3 and all(parts)


class OidcVerifier:
    """Verify GitHub Actions and granted OIDC JWTs against their issuers' JWKS, bound to this board's audience."""

    def __init__(self, audience: str, trusted_issuers: Callable[[], Iterable[str]],
                 static_jwks: Optional[Dict[str, dict]] = None):
        self.audience = audience
        self.trusted_issuers = trusted_issuers
        self.static_jwks = dict(static_jwks or {})
        self.cache: Dict[str, Tuple[float, dict]] = {}
        self.lock = threading.Lock()

    def allowed_issuers(self) -> set:
        issuers = {GITHUB_ISSUER}
        for iss in self.trusted_issuers():
            issuers.add(iss)
        return issuers

    def fetch_json(self, url: str) -> dict:
        req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "herdctrl-board"})
        try:
            with NO_REDIRECT.open(req, timeout=DISCOVERY_TIMEOUT_S) as resp:
                if resp.status != 200:
                    raise BoardError(401, "unauthorized", f"OIDC discovery answered {resp.status}")
                return json.loads(resp.read(262_144))
        except urllib.error.HTTPError as err:
            raise BoardError(401, "unauthorized", f"OIDC discovery answered {err.code}") from None
        except (urllib.error.URLError, ValueError, OSError):
            raise BoardError(401, "unauthorized", "OIDC discovery did not answer") from None

    def jwks_for(self, iss: str, force: bool = False) -> dict:
        if iss in self.static_jwks:
            return self.static_jwks[iss]
        with self.lock:
            cached = self.cache.get(iss)
            if not force and cached and cached[0] > time.time():
                return cached[1]
        config = self.fetch_json(iss.rstrip("/") + "/.well-known/openid-configuration")
        if config.get("issuer") != iss:
            raise BoardError(401, "unauthorized", f"cannot load keys for issuer {iss}: discovery names another issuer")
        jwks_uri = config.get("jwks_uri")
        parsed = urllib.parse.urlsplit(jwks_uri) if isinstance(jwks_uri, str) else None
        if not parsed or parsed.scheme != "https" or private_host(parsed.hostname or ""):
            raise BoardError(401, "unauthorized", f"cannot load keys for issuer {iss}: jwks_uri isn't a public https URL")
        jwks = self.fetch_json(jwks_uri)
        with self.lock:
            if len(self.cache) >= CACHE_MAX:
                self.cache.pop(next(iter(self.cache)))
            self.cache[iss] = (time.time() + JWKS_TTL_S, jwks)
        return jwks

    def verify(self, token: str) -> Caller:
        """Verify an OIDC JWT and return an un-admitted `Caller` carrying `who` for grant evaluation."""
        try:
            import jwt
        except ImportError:
            raise BoardError(501, "no_oidc", "install the hosted extra (PyJWT[crypto]) to verify OIDC tokens") from None
        try:
            header = jwt.get_unverified_header(token)
            unverified = jwt.decode(token, options={"verify_signature": False})
        except jwt.PyJWTError:
            raise BoardError(401, "unauthorized", "invalid OIDC token") from None
        iss = unverified.get("iss")
        if not isinstance(iss, str) or iss not in self.allowed_issuers():
            raise BoardError(401, "unauthorized", f"untrusted OIDC issuer {iss!r}")
        key = self.find_key(jwt, iss, header.get("kid"))
        try:
            claims = jwt.decode(token, key, algorithms=ALGORITHMS, audience=self.audience, issuer=iss,
                                options={"require": ["exp", "sub", "aud", "iss"]})
        except jwt.PyJWTError as err:
            raise BoardError(401, "unauthorized", f"invalid OIDC token: {err}") from None
        expires = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(int(claims["exp"])))
        if iss == GITHUB_ISSUER:
            repo = str(claims.get("repository") or "")
            if not repo:
                raise BoardError(401, "unauthorized", "GitHub Actions token is missing repository claim")
            rid = str(claims.get("repository_id") or repo)
            caller = Caller(f"github:repo:{rid}", "workflow", repo, repo, Access.of("all"), expires=expires)
            who: Dict[str, Any] = {"kind": "github", "repository": repo}
            if claims.get("repository_id") is not None:
                who["repositoryId"] = str(claims["repository_id"])
            for claim_key, who_key in (("workflow_ref", "workflowRef"), ("ref", "ref"), ("event_name", "event")):
                if claims.get(claim_key) is not None:
                    who[who_key] = str(claims[claim_key])
            caller.extra["who"] = who
            return caller
        sub = str(claims["sub"])
        principal = f"oidc:{issuer_name(iss)}:{sub}"
        caller = Caller(principal, "workflow", sub[:128], sub[:128], Access.of("all"), expires=expires)
        caller.extra["who"] = {"kind": "oidc", "issuer": iss, "claims": claims}
        return caller

    def find_key(self, jwt_mod, iss: str, kid: Optional[str]):
        for force in (False, True):
            jwks = self.jwks_for(iss, force=force)
            keys = jwks.get("keys") or []
            matched = [k for k in keys if kid is None or k.get("kid") == kid]
            if matched:
                return jwt_mod.PyJWK.from_dict(matched[0]).key
            if iss in self.static_jwks:
                break
        raise BoardError(401, "unauthorized", f"no matching signing key for issuer {iss}")
