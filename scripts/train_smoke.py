"""Smoke-тест стека дообучения: QLoRA-SFT на 20 синтетических примерах.

Проверяет, что на этой машине реально работает цепочка
transformers + peft + trl + bitsandbytes на ROCm, и замеряет VRAM/время.

Запуск (в ~/ft или любом venv с зависимостями):
    python scripts/train_smoke.py
    python scripts/train_smoke.py --model Qwen/Qwen2.5-7B-Instruct --steps 5
"""

from __future__ import annotations

import argparse
import json
import time

SYSTEM = "Ты корпоративный консультант. Отвечай только по документам, кратко."
SAMPLES = [
    ("Сколько дней отпуска без сохранения зарплаты?", "До 14 календарных дней в году."),
    ("Как оформить командировку на один день?", "Приказом руководителя; суточные не выплачиваются."),
    ("Где взять шаблон заявления на отпуск?", "В разделе «Кадры → Шаблоны документов»."),
    ("Кто утверждает график отпусков?", "Руководитель подразделения, не позднее 17 декабря."),
    ("Что делать при утере пропуска?", "Сообщить в СБ и написать заявление на восстановление."),
    ("Срок хранения приказов по личному составу?", "75 лет."),
    ("Как получить справку 2-НДФЛ?", "Заказать в бухгалтерии или через личный кабинет."),
    ("Можно ли продлить отпуск по болезни?", "Да, на дни болезни, подтверждённые больничным."),
    ("Норма часов в неделю?", "40 часов, для отдельных категорий — сокращённая."),
    ("Куда обращаться по вопросам охраны труда?", "В службу охраны труда, каб. 214."),
]


def build_dataset(rows):
    from datasets import Dataset

    records = [
        {
            "messages": [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": question},
                {"role": "assistant", "content": answer},
            ]
        }
        for question, answer in rows
    ]
    return Dataset.from_list(records)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="Qwen/Qwen2.5-0.5B-Instruct")
    parser.add_argument("--steps", type=int, default=5)
    parser.add_argument("--max-seq", type=int, default=512)
    parser.add_argument("--output", default="./smoke-adapter")
    args = parser.parse_args()

    import torch
    from peft import LoraConfig
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig
    from trl import SFTConfig, SFTTrainer

    if not torch.cuda.is_available():
        raise SystemExit("GPU не виден PyTorch: проверьте ROCm и группы render/video")

    print("device:", torch.cuda.get_device_name(0))
    quant = BitsAndBytesConfig(
        load_in_4bit=True,
        bnb_4bit_quant_type="nf4",
        bnb_4bit_compute_dtype=torch.bfloat16,
        bnb_4bit_use_double_quant=True,
    )
    tokenizer = AutoTokenizer.from_pretrained(args.model, trust_remote_code=True)
    model = AutoModelForCausalLM.from_pretrained(
        args.model, quantization_config=quant, device_map="auto", trust_remote_code=True
    )
    model.config.use_cache = False

    peft = LoraConfig(
        r=16,
        lora_alpha=32,
        lora_dropout=0.05,
        bias="none",
        task_type="CAUSAL_LM",
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
    )
    config = SFTConfig(
        output_dir=args.output,
        max_steps=args.steps,
        per_device_train_batch_size=1,
        gradient_accumulation_steps=4,
        learning_rate=2e-4,
        max_length=args.max_seq,
        logging_steps=1,
        save_strategy="no",
        report_to=[],
        gradient_checkpointing=True,
        bf16=torch.cuda.is_bf16_supported(),
        fp16=not torch.cuda.is_bf16_supported(),
        dataset_text_field="messages",
    )

    trainer = SFTTrainer(
        model=model,
        args=config,
        train_dataset=build_dataset(SAMPLES),
        peft_config=peft,
        processing_class=tokenizer,
    )

    started = time.time()
    result = trainer.train()
    elapsed = time.time() - started
    trainer.save_model(args.output)

    summary = {
        "model": args.model,
        "steps": args.steps,
        "loss": round(float(result.training_loss), 4),
        "seconds": round(elapsed, 1),
        "seconds_per_step": round(elapsed / max(args.steps, 1), 2),
        "vram_peak_gb": round(torch.cuda.max_memory_allocated() / 1024**3, 2),
        "adapter": args.output,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
