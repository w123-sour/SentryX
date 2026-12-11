"""Dialogue wire contract; decision and tool engines plug in through the domain port."""

from typing import Literal

from fastapi import APIRouter
from pydantic import model_validator

from companion.contracts.models import Contract, Id, Score, Text
from companion.platform.http import expose

Route = Literal["direct", "clarify", "agent", "handoff", "fallback"]


class DialogueIn(Contract):
    request_id: Id
    thread_id: Id
    turn_id: Id
    text: Text
    locale: str = "zh-CN"


class MediaAction(Contract):
    type: Literal["play", "pause", "resume", "next", "set_volume", "standby"]
    media_id: Id | None = None
    volume: Score | None = None

    @model_validator(mode="after")
    def required_argument(self) -> "MediaAction":
        if self.type in {"play", "next"} and self.media_id is None:
            raise ValueError("this action requires a media ID")
        if self.type == "set_volume" and self.volume is None:
            raise ValueError("this action requires a volume")
        return self


class DialogueOut(Contract):
    reply_text: Text
    route: Route
    needs_clarification: bool
    client_action: MediaAction | None = None


router = APIRouter(prefix="/api/v1", tags=["dialogue"])
expose(
    router,
    "dialogue",
    "POST",
    "/dialogues",
    "create_dialogue",
    DialogueOut,
    body=DialogueIn,
    roles=("device", "staff"),
)
