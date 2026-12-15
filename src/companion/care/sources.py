"""Care source correlation is separate from elder and thread authorization."""

from typing import Protocol

from companion.contracts.ports import AuthContext
from companion.voice.turns import TurnVerifier


class CareSpeech(Protocol):
    @property
    def turn_verifier(self) -> TurnVerifier: ...

    def session_for_text(
        self, device_id: str, binding_version: int | None, turn_id: str, text: str
    ) -> str | None: ...

    def verify_health_call(
        self, device_id: str, binding_version: int | None, source: str
    ) -> bool: ...


def verified_source(speech: CareSpeech | None, actor: AuthContext, source: str, text: str) -> bool:
    device = actor.device_id
    if not speech or not device or actor.binding_version is None:
        return False
    if not source.startswith("sess_"):
        return speech.verify_health_call(device, actor.binding_version, source)
    # Omitting session_id would skip the registry's session check. Never derive it
    # from the caller's source string or from a Care collection thread.
    session = speech.session_for_text(device, actor.binding_version, source, text)
    return bool(session and speech.turn_verifier.verify(device, source, session).writable)
