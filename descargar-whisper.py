"""Descarga lo que necesita Whisper: el modelo medium, el que ajusta los tiempos (español) y el que separa hablantes.
Solo hace falta una vez y con internet: C:\\whisperx\\venv\\Scripts\\python.exe descargar-whisper.py [token]
El token de Hugging Face es solo para separar hablantes (tambien con Parakeet). Es gratis: acepta antes las condiciones en
https://huggingface.co/pyannote/speaker-diarization-community-1 y crealo en https://huggingface.co/settings/tokens"""
import sys
import whisperx
from huggingface_hub import snapshot_download

whisperx.load_model("medium", "cpu", compute_type="int8", language="es")
whisperx.load_align_model(language_code="es", device="cpu")
print("Whisper: listo")
if len(sys.argv) > 1:
    snapshot_download("pyannote/speaker-diarization-community-1", token=sys.argv[1])
    print("Separar hablantes: listo")
else:
    print("Sin token: funcionara, pero sin separar a los demas hablantes entre si.")
