#!/usr/bin/env bash
# Подготовка Ubuntu 24.04 к обучению Qwen2.5 на AMD RX 6800 XT (gfx1030).
# Запуск: bash scripts/ubuntu_rocm_bootstrap.sh
# Идемпотентен: повторный запуск не ломает установленное.
set -euo pipefail

log() { printf '\n=== %s ===\n' "$*"; }
fail() { printf '\n[ОШИБКА] %s\n' "$*" >&2; exit 1; }

log "Проверка окружения"
. /etc/os-release
[[ "${VERSION_ID:-}" == "24.04" ]] || fail "нужен Ubuntu 24.04 LTS (сейчас ${PRETTY_NAME:-?}); ROCm 6.4 поддерживает 24.04"
lspci | grep -qi "Radeon RX 6800" || fail "RX 6800 XT не найдена в lspci"
echo "OK: $PRETTY_NAME"

log "Базовые пакеты"
sudo apt update
sudo apt install -y build-essential git curl wget ca-certificates gnupg \
                    python3-venv python3-pip htop tmux \
                    "linux-headers-$(uname -r)"

log "Репозиторий ROCm 6.4"
sudo mkdir -p --mode=0755 /etc/apt/keyrings
if [[ ! -f /etc/apt/keyrings/rocm.asc ]]; then
    curl -fsSL https://repo.radeon.com/rocm/rocm.gpg | sudo tee /etc/apt/keyrings/rocm.asc >/dev/null
fi
echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/rocm.asc] https://repo.radeon.com/rocm/apt/6.4 noble main" \
    | sudo tee /etc/apt/sources.list.d/rocm.list >/dev/null
sudo apt update
sudo apt install -y rocm-hip-runtime rocm-dev rocm-smi-lib rocminfo

log "Права на GPU"
sudo usermod -aG render,video "$USER"

log "Проверка ROCm"
export PATH="/opt/rocm/bin:$PATH"
rocminfo | grep -E "Name:\s+gfx|Marketing Name" | head -6 || fail "rocminfo не видит GPU"
rocm-smi --showproductname 2>/dev/null | head -5 || true

log "Python-окружение"
if [[ ! -d "$HOME/ft" ]]; then python3 -m venv "$HOME/ft"; fi
# shellcheck disable=SC1091
source "$HOME/ft/bin/activate"
python -m pip install --upgrade pip wheel setuptools

log "PyTorch (ROCm 6.2)"
pip install torch --index-url https://download.pytorch.org/whl/rocm6.2

log "Библиотеки обучения"
pip install "transformers>=4.46" "peft>=0.13" "trl>=0.12" "accelerate>=1.0" \
            "datasets>=3.0" "bitsandbytes>=0.45" sentencepiece protobuf

log "Smoke: torch + GPU"
python - <<'PY'
import torch
print("torch:", torch.__version__)
print("cuda:", torch.cuda.is_available())
if torch.cuda.is_available():
    print("device:", torch.cuda.get_device_name(0))
    x = torch.randn(1024, 1024, device="cuda", dtype=torch.float16)
    y = x @ x
    print("matmul ok:", float(y.mean()))
else:
    raise SystemExit("GPU не виден PyTorch")
PY

log "Smoke: 4-bit загрузка Qwen2.5-0.5B"
python - <<'PY'
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig

model_id = "Qwen/Qwen2.5-0.5B-Instruct"
quant = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4",
                           bnb_4bit_compute_dtype=torch.bfloat16)
tok = AutoTokenizer.from_pretrained(model_id)
model = AutoModelForCausalLM.from_pretrained(model_id, quantization_config=quant, device_map="auto")
inputs = tok("Ответь одним словом: столица Франции?", return_tensors="pt").to(model.device)
out = model.generate(**inputs, max_new_tokens=8)
print("ответ:", tok.decode(out[0][inputs["input_ids"].shape[1]:], skip_special_tokens=True))
print("VRAM занято, ГБ:", round(torch.cuda.max_memory_allocated() / 1024**3, 2))
PY

log "Готово"
cat <<'TXT'
Дальше:
  1) перелогиниться (группы render/video), проверить `rocminfo | grep gfx1030`;
  2) запустить тест обучения:  python scripts/train_smoke.py  (после клонирования репозитория);
  3) прислать вывод: rocminfo, torch-версию, VRAM из smoke-теста.
TXT
