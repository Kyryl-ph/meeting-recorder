"""Descarga Parakeet TDT 0.6b v3 (NVIDIA, licencia CC-BY-4.0) y el detector de voz Silero en modelos/. Unos 630 MB.
Solo hace falta una vez y con internet: C:\\whisperx\\venv\\Scripts\\python.exe descargar-parakeet.py
Antes: C:\\whisperx\\venv\\Scripts\\python.exe -m pip install onnx-asr==0.13.0"""
import os
from pathlib import Path
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
from huggingface_hub import snapshot_download

M = Path(__file__).resolve().parent / "modelos"
snapshot_download("istupakov/parakeet-tdt-0.6b-v3-onnx", revision="14bad591109f9512ad41f964d38c55b3c5d4a67e",
                  local_dir=M / "parakeet-tdt-0.6b-v3", allow_patterns=["*.int8.onnx", "config.json", "vocab.txt", "nemo128.onnx", "README.md"])
snapshot_download("onnx-community/silero-vad", local_dir=M / "silero-vad", allow_patterns=["onnx/model.onnx"])
(M / "silero-vad" / "onnx" / "model.onnx").replace(M / "silero-vad" / "silero_vad.onnx")
print("Listo:", M)
