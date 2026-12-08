"""System 2 boundary. Day02 uses fakes; Day04 replaces this with a real provider."""

from __future__ import annotations

from typing import Protocol

from companion.contracts.ports import AuthContext


class S2Responder(Protocol):
    async def respond(self, text: str, auth_context: AuthContext) -> str | None: ...


class UnavailableS2:
    async def respond(self, text: str, auth_context: AuthContext) -> str | None:
        return None


class StaticS2:
    def __init__(self, reply: str = "我在听，您慢慢说。") -> None:
        self._reply = reply

    async def respond(self, text: str, auth_context: AuthContext) -> str | None:
        return self._reply
