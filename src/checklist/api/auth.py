
"""Verify service credentials issued by the configured internal gateway."""
from dataclasses import dataclass, field
import re

import jwt

from checklist.runtime_config import credential


_SUBJECT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.@:-]{0,127}")


@dataclass(frozen=True)
class Identity:
    subject: str
    scopes: frozenset[str]


@dataclass(frozen=True)
class TokenVerifier:
    issuer: str
    audience: str
    algorithm: str
    key: str = field(repr=False)

    def __post_init__(self):
        if self.algorithm != "HS256" or len(self.key.encode("utf-8")) < 32:
            raise ValueError("Internal gateway requires a 256-bit HS256 key")
        if not self.issuer.strip() or not self.audience.strip():
            raise ValueError("Internal issuer and audience required")

    @classmethod
    def from_env(cls, settings, env):
        return cls(env["CHECKLIST_INTERNAL_ISSUER"], env["CHECKLIST_INTERNAL_AUDIENCE"],
                   env.get("CHECKLIST_INTERNAL_ALGORITHM", "HS256"),
                   credential(settings.credentials_dir, env["CHECKLIST_INTERNAL_KEY_FILE"]))

    def verify(self, token):
        if len(token) > 8192:
            raise jwt.InvalidTokenError("Token exceeds limit")
        claims = jwt.decode(token, self.key, algorithms=[self.algorithm], issuer=self.issuer,
                            audience=self.audience, options={"require": ["iss", "aud", "sub", "exp"]})
        subject = claims["sub"]
        if not _SUBJECT.fullmatch(subject):
            raise jwt.InvalidTokenError("Invalid internal subject")
        permissions = claims.get("scope", "")
        if not isinstance(permissions, str):
            raise jwt.InvalidTokenError("Invalid scope claim")
        return Identity(subject, frozenset(permissions.split()))
