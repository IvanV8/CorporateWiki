#!/usr/bin/env bash
# Диагностика GPU в WSL2 для ROCm. Запуск: wsl -d Ubuntu -- bash /mnt/c/.../scripts/rocm_probe.sh
set +e

echo "=== OS ==="
. /etc/os-release 2>/dev/null && echo "$PRETTY_NAME (codename: ${VERSION_CODENAME:-?})"
uname -r

echo "=== devices ==="
ls -l /dev/dxg /dev/kfd 2>&1

echo "=== drm ==="
ls /sys/class/drm 2>/dev/null | head -10

echo "=== dmesg (amdgpu/dxg) ==="
dmesg 2>/dev/null | grep -i -E "amdgpu|dxg" | tail -8

echo "=== rocm ==="
command -v rocminfo >/dev/null 2>&1 && (rocminfo | grep -E "Name:|gfx" | head -8) || echo "rocminfo: не установлен"

echo "=== python/torch ==="
python3 -c 'import torch; print("torch", torch.__version__, "cuda:", torch.cuda.is_available())' 2>&1 | tail -2

echo "=== vulkan ==="
command -v vulkaninfo >/dev/null 2>&1 && vulkaninfo --summary 2>/dev/null | head -12 || echo "vulkaninfo: нет"
