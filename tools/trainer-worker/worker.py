"""Воркер обучения: забирает задания у training-сервиса и реально обучает QLoRA на GPU.

Запускается на хосте (Windows + ROCm), потому что контейнер GPU не видит.
Использует venv `train-win` (torch 2.15+rocm10.2, transformers, peft, trl).

Переменные окружения:
  TRAINING_URL   — прямой адрес training (по умолчанию http://127.0.0.1:8089)
  WORKER_TOKEN   — сервисный токен (по умолчанию dev-worker-token)
  MODELS_ROOT    — каталог с весами (по умолчанию <train-win>/artifacts)
  ARTIFACTS_DIR  — куда складывать адаптеры
  POLL_SECONDS   — пауза между опросами очереди
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

TRAINING_URL = os.environ.get("TRAINING_URL", "http://127.0.0.1:8089").rstrip("/")
WORKER_TOKEN = os.environ.get("WORKER_TOKEN", "dev-worker-token")
POLL_SECONDS = float(os.environ.get("POLL_SECONDS", "5"))
ROOT = Path(os.environ.get("TRAIN_WIN_ROOT", r"C:\Users\ibelo\Documents\deepseek-harness\train-win"))
MODELS_ROOT = Path(os.environ.get("MODELS_ROOT", ROOT / "artifacts"))
ARTIFACTS_DIR = Path(os.environ.get("ARTIFACTS_DIR", ROOT / "artifacts" / "jobs"))

MODEL_DIRS = {
    "Qwen/Qwen2.5-0.5B-Instruct": MODELS_ROOT / "qwen",
    "Qwen/Qwen2.5-7B-Instruct": MODELS_ROOT / "qwen7b",
}


def call(path: str, payload: dict | None = None, method: str = "POST"):
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(
        f"{TRAINING_URL}{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json", "X-Worker-Token": WORKER_TOKEN},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            body = response.read()
            if response.status == 204 or not body:
                return None
            return json.loads(body)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        raise RuntimeError(f"{method} {path} -> {exc.code}: {detail}") from exc


def write_dataset(examples: list[dict], target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as handle:
        for example in examples:
            record = {
                "messages": [
                    {"role": "system", "content": "Ты корпоративный консультант. Отвечай по документам."},
                    {"role": "user", "content": example["question"]},
                    {"role": "assistant", "content": example["reference_answer"]},
                ]
            }
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return target


def train_on_examples(job: dict, examples: list[dict]) -> Path:
    import torch
    from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig

    if not torch.cuda.is_available():
        raise RuntimeError("GPU не виден PyTorch: проверьте ROCm")

    model_id = job["base_model"]
    model_dir = MODEL_DIRS.get(model_id)
    if model_dir is None or not model_dir.is_dir():
        raise RuntimeError(f"Нет локальных весов для {model_id}; доступны: {sorted(MODEL_DIRS)}")

    hyper = job.get("hyperparams") or {}
    method = job["method"]
    seq = int(hyper.get("max_seq_length", 512))
    epochs = int(hyper.get("epochs", 3))
    batch_size = int(hyper.get("batch_size", 1))
    lora_r = int(hyper.get("lora_r", 16))
    lr = float(hyper.get("learning_rate", 2e-4))
    total_steps = int((job.get("progress") or {}).get("total_steps") or 0)

    print(f"job={job['id']} model={model_id} method={method} examples={len(examples)} seq={seq}", flush=True)

    load_options: dict = {
        "torch_dtype": torch.float16,
        "local_files_only": True,
        "low_cpu_mem_usage": True,
        "attn_implementation": "sdpa",
    }
    if method == "qlora":
        load_options["quantization_config"] = BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_quant_type="nf4",
            bnb_4bit_compute_dtype=torch.float16,
        )
        load_options["device_map"] = {"": "cuda:0"}

    tokenizer = AutoTokenizer.from_pretrained(str(model_dir), local_files_only=True)
    model = AutoModelForCausalLM.from_pretrained(str(model_dir), **load_options)
    model.config.use_cache = False
    if method == "qlora":
        model = prepare_model_for_kbit_training(
            model, use_gradient_checkpointing=True, gradient_checkpointing_kwargs={"use_reentrant": False}
        )
    else:
        model.to("cuda:0")
        model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})

    lora = LoraConfig(
        r=lora_r,
        lora_alpha=lora_r * 2,
        lora_dropout=0,
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
        task_type="CAUSAL_LM",
    )
    model = get_peft_model(model, lora, autocast_adapter_dtype=True)
    model.train()
    trainable = [parameter for parameter in model.parameters() if parameter.requires_grad]
    optimizer = torch.optim.AdamW(trainable, lr=lr)

    def encode(example: dict):
        messages = example.get("messages") or [
            {"role": "system", "content": "Ты корпоративный консультант. Отвечай по документам."},
            {"role": "user", "content": example["question"]},
            {"role": "assistant", "content": example["reference_answer"]},
        ]
        text = tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=False)
        encoded = tokenizer(text, truncation=True, max_length=seq, return_tensors="pt")
        return encoded["input_ids"][0], encoded["attention_mask"][0]

    tensors = [encode(example) for example in examples]
    steps_per_epoch = max(1, math.ceil(len(tensors) / batch_size))
    total_steps = total_steps or steps_per_epoch * epochs
    step = 0
    losses: list[float] = []
    started = time.time()

    for epoch in range(epochs):
        for index in range(0, len(tensors), batch_size):
            batch = tensors[index:index + batch_size]
            width = max(item[0].shape[0] for item in batch)
            input_ids = torch.full((len(batch), width), tokenizer.pad_token_id or 0, dtype=torch.long)
            attention = torch.zeros((len(batch), width), dtype=torch.long)
            for row, (ids, mask) in enumerate(batch):
                input_ids[row, : ids.shape[0]] = ids
                attention[row, : mask.shape[0]] = mask
            input_ids = input_ids.to("cuda:0")
            attention = attention.to("cuda:0")
            outputs = model(input_ids=input_ids, attention_mask=attention, labels=input_ids)
            loss = outputs.loss
            loss.backward()
            optimizer.step()
            optimizer.zero_grad(set_to_none=True)
            step += 1
            value = float(loss.detach().cpu())
            losses.append(value)
            epoch_value = epoch + (index + len(batch)) / max(1, len(tensors))
            memory = torch.cuda.max_memory_allocated() / 1024**3
            print(f"step={step}/{total_steps} loss={value:.4f} epoch={epoch_value:.2f} vram={memory:.2f}", flush=True)
            response = call(
                f"/internal/v1/training/jobs/{job['id']}:progress",
                {
                    "step": step,
                    "total_steps": total_steps,
                    "epoch": round(epoch_value, 4),
                    "loss": round(value, 6),
                    "val_loss": None,
                    "gpu_mem_gb": round(memory, 3),
                    "message": f"шаг {step}: loss {value:.4f}",
                },
            )
            if response and response.get("status") == "cancelled":
                raise Cancelled()

    target = ARTIFACTS_DIR / job["id"] / "adapter"
    target.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(str(target))
    tokenizer.save_pretrained(str(target))
    elapsed = time.time() - started
    print(f"done steps={step} elapsed={elapsed:.1f}s mean_loss={sum(losses)/max(1,len(losses)):.4f}", flush=True)
    return target


class Cancelled(Exception):
    pass


def handle(job: dict, examples: list[dict]) -> None:
    try:
        target = train_on_examples(job, examples)
        call(
            f"/internal/v1/training/jobs/{job['id']}:finish",
            {
                "status": "succeeded",
                "artifact_uri": target.resolve().as_uri(),
                "examples_trained": len(examples),
            },
        )
    except Cancelled:
        print("задание отменено", flush=True)
    except Exception as exc:  # noqa: BLE001 - ошибка должна попасть в задание
        traceback.print_exc()
        try:
            call(
                f"/internal/v1/training/jobs/{job['id']}:finish",
                {"status": "failed", "error": f"{type(exc).__name__}: {exc}"[:2000]},
            )
        except Exception:  # noqa: BLE001 - сервис недоступен, задание останется running
            print("не удалось отправить статус failed", flush=True)


def main() -> int:
    print(f"worker: {TRAINING_URL} models={MODELS_ROOT}", flush=True)
    while True:
        try:
            claimed = call("/internal/v1/training/claim", {})
        except Exception as exc:  # noqa: BLE001 - сеть может быть недоступна
            print(f"claim error: {exc}", flush=True)
            time.sleep(POLL_SECONDS)
            continue
        if not claimed:
            time.sleep(POLL_SECONDS)
            continue
        job = claimed["job"]
        examples = claimed.get("examples") or []
        write_dataset(examples, ARTIFACTS_DIR / job["id"] / "dataset.jsonl")
        handle(job, examples)


if __name__ == "__main__":
    sys.exit(main())
