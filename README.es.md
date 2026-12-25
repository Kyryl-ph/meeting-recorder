# Grabadora de reuniones

[English](README.md)

Programa para Windows que detecta cuándo empieza una reunión (Meet, Zoom, Teams o Webex), la graba y la transcribe **en tu propio ordenador. El audio no sale de él.**

![Ventana al acabar una reunión: transcribir o no, y con qué motor](docs/window.png)

- **Dos pistas separadas:** tu micrófono y los demás, así siempre sabe qué has dicho tú.
- **Separa a los demás hablantes** cuando hay más de dos personas.
- **No transcribe nada sin preguntar.** Al acabar eliges si transcribir y con qué motor.
- **Es difícil perder una grabación:** respeta el tiempo real si se corta el audio, avisa si una pista está muda y se reabre sola.
- Te recuerda avisar a los asistentes de que se graba.

## Parakeet o Whisper

| | Parakeet (NVIDIA) | Whisper (OpenAI) |
|---|---|---|
| **Elígelo si** | Tienes un ordenador o portátil normal, sin tarjeta gráfica NVIDIA | Tienes una tarjeta gráfica NVIDIA o necesitas un idioma que Parakeet no conoce |
| **Funciona con** | El procesador (CPU) | La tarjeta gráfica NVIDIA (GPU) si la hay; si no, la CPU, mucho más lento |
| **Idiomas** | 25 europeos, los detecta solo | Unos 100, pero hay que indicarle cuál |
| **Memoria en nuestra prueba** | 0,9 GB | 2,8 GB |
| **Descarga** | Unos 630 MB | Unos 1,9 GB |
| **Punto débil** | Puede confundir el idioma en frases de dos o tres palabras | Lento sin tarjeta gráfica |

Si dudas, empieza por Parakeet.

Prueba en un portátil sin tarjeta NVIDIA (Ryzen 7 5700U, 4 hilos), con 20 audios en español de texto conocido (306 segundos de audiolibros de MLS):

| Motor | Palabras mal | Tiempo |
|---|---|---|
| Parakeet TDT 0.6b v3 (int8) | 2,8 % | 60 s |
| Whisper medium (int8) | 3,8 % | 252 s |

Es una muestra pequeña y de voz leída, no de reuniones, y el portátil hacía otras cosas a la vez, así que los tiempos son orientativos. Se repite con `comparar-motores.py`. El código puede usar Whisper con tarjeta gráfica, pero **aún no se ha probado**: si lo pruebas, cuéntanos el resultado.

**¿Dudas, o resultados de tu ordenador?** [Abre un issue](https://github.com/Kyryl-ph/meeting-recorder/issues), en español o en inglés.

## Instalar

Necesitas Windows 10 u 11, Python 3.13 (la versión con la que se ha probado) y [ffmpeg](https://ffmpeg.org/download.html) en el PATH. En PowerShell, dentro de la carpeta del proyecto:

```powershell
# 1. La grabadora
py -3 -m pip install pyaudiowpatch numpy psutil pycaw comtypes

# 2. El transcriptor, en esta carpeta exacta
py -3 -m venv C:\whisperx\venv
C:\whisperx\venv\Scripts\python.exe -m pip install whisperx==3.8.6 onnx-asr==0.13.0

# 3. Los modelos: uno o los dos. Solo aquí hace falta internet
C:\whisperx\venv\Scripts\python.exe descargar-parakeet.py
C:\whisperx\venv\Scripts\python.exe descargar-whisper.py TU_TOKEN_DE_HUGGING_FACE
```

El token es gratis y solo sirve para descargar el modelo que separa hablantes, que usan los dos motores. Antes acepta sus condiciones en [su página](https://huggingface.co/pyannote/speaker-diarization-community-1) y luego [crea el token](https://huggingface.co/settings/tokens). Sin él, todo lo demás funciona.

Para usar Whisper con una tarjeta NVIDIA, instala además PyTorch con CUDA:

```powershell
C:\whisperx\venv\Scripts\python.exe -m pip install torch==2.8.0 torchaudio==2.8.0 torchvision==0.23.0 --index-url https://download.pytorch.org/whl/cu128
```

## Usar

| Archivo | Qué hace |
|---|---|
| `Grabadora.bat` | Grabadora de un botón |
| `instalar-tareas.ps1` | La deja en segundo plano; empieza sola cuando hay reunión |
| `Transcribir-pendientes.bat` | Transcribe las reuniones que dejaste para luego |

El audio se guarda en `grabaciones/` y el texto en `grabaciones/transcripciones/`. Las reuniones se tratan como español. Para otro idioma: `transcribir_vigilante.py --una-vez --idioma en`, con el Python de `C:\whisperx\venv`.

Hecho por [Kyrylo Dubilyer](https://www.linkedin.com/in/kyrylo-dubilyer) con agentes de programación (Claude Code). Parakeet es de NVIDIA (CC-BY-4.0).
