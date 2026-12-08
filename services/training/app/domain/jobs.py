from typing import Literal

Method = Literal["sft", "lora", "qlora"]
Status = Literal["queued", "running", "succeeded", "failed", "cancelled"]
TERMINAL_STATUSES = frozenset({"succeeded", "failed", "cancelled"})


def total_steps(examples_used: int, batch_size: int, epochs: int) -> int:
    return ((examples_used + batch_size - 1) // batch_size) * epochs


def precision_warning(method: Method) -> str:
    if method == "qlora":
        return "QLoRA использует 4-bit (NF4) квантизацию базовой модели."
    return f"{method.upper()} использует fp16. Проверьте запас памяти при реальном обучении."
