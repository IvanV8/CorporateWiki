from typing import Literal

from pydantic import BaseModel, StrictInt


class Message(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str


class Choice(BaseModel):
    index: StrictInt
    message: Message
    finish_reason: Literal["stop", "length", "content_filter"]


class TokenUsage(BaseModel):
    prompt_tokens: StrictInt
    completion_tokens: StrictInt
    total_tokens: StrictInt | None = None


class Completion(BaseModel):
    id: str
    model: str
    choices: list[Choice]
    usage: TokenUsage
    object: str = "chat.completion"
    created: StrictInt | None = None
    model_fallback_used: bool = False
