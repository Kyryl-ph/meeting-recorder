# Meeting recorder

[Español](README.es.md)

A Windows recorder that notices when a meeting starts (Meet, Zoom, Teams or Webex), records it and transcribes it **on your own computer. No audio leaves the machine.**

![Window shown when a meeting ends: transcribe or not, and with which engine](docs/window.png)

- **Two separate tracks:** your microphone and everyone else, so it always knows what you said.
- **Separates the other speakers** when there are more than two people.
- **Nothing is transcribed without asking.** When the meeting ends you choose whether to transcribe it, and with which engine.
- **Hard to lose a recording:** it keeps real time if audio drops, warns when a track is silent, and restarts by itself.
- It reminds you to tell people they are being recorded.

The interface and the code comments are in Spanish.

## Parakeet or Whisper?

| | Parakeet (NVIDIA) | Whisper (OpenAI) |
|---|---|---|
| **Choose it if** | You have a normal computer or laptop without an NVIDIA graphics card | You have an NVIDIA graphics card, or need a language Parakeet does not know |
| **Runs on** | Processor (CPU) | NVIDIA graphics card (GPU) if there is one, otherwise the CPU, much slower |
| **Languages** | 25 European languages, detected automatically | About 100, but you must set the language |
| **Memory used in our test** | 0.9 GB | 2.8 GB |
| **Download** | About 630 MB | About 1.9 GB |
| **Weak point** | May pick the wrong language in phrases of two or three words | Slow without a graphics card |

If in doubt, start with Parakeet.

Test on a laptop without an NVIDIA card (Ryzen 7 5700U, 4 threads), with 20 Spanish clips of known text (306 seconds of audiobooks from the MLS dataset):

| Engine | Words wrong | Time |
|---|---|---|
| Parakeet TDT 0.6b v3 (int8) | 2.8% | 60 s |
| Whisper medium (int8) | 3.8% | 252 s |

It is a small sample of read speech, not meetings, and the laptop was doing other work, so treat the times as approximate. Repeat it with `comparar-motores.py`. Whisper on a graphics card is supported in the code but **has not been tested yet**: if you try it, please share the result.

**Questions, or results from your computer?** [Open an issue](https://github.com/Kyryl-ph/meeting-recorder/issues).

## Install

You need Windows 10 or 11, Python 3.13 (the version it was tested with) and [ffmpeg](https://ffmpeg.org/download.html) in the PATH. Run this in PowerShell, inside the project folder:

```powershell
# 1. The recorder
py -3 -m pip install pyaudiowpatch numpy psutil pycaw comtypes

# 2. The transcriber, in this exact folder
py -3 -m venv C:\whisperx\venv
C:\whisperx\venv\Scripts\python.exe -m pip install whisperx==3.8.6 onnx-asr==0.13.0

# 3. The models: one or both. Internet is only needed here
C:\whisperx\venv\Scripts\python.exe descargar-parakeet.py
C:\whisperx\venv\Scripts\python.exe descargar-whisper.py YOUR_HUGGING_FACE_TOKEN
```

The token is free and only used to download the model that separates speakers, which both engines use. First accept its conditions on [its page](https://huggingface.co/pyannote/speaker-diarization-community-1), then [create the token](https://huggingface.co/settings/tokens). Without it everything else works.

To use Whisper on an NVIDIA card, also install PyTorch with CUDA:

```powershell
C:\whisperx\venv\Scripts\python.exe -m pip install torch==2.8.0 torchaudio==2.8.0 torchvision==0.23.0 --index-url https://download.pytorch.org/whl/cu128
```

## Use

| File | What it does |
|---|---|
| `Grabadora.bat` | One-button recorder |
| `instalar-tareas.ps1` | Leaves it running in the background, starting by itself when there is a meeting |
| `Transcribir-pendientes.bat` | Transcribes the meetings you left for later |

Audio is saved in `grabaciones/` and text in `grabaciones/transcripciones/`. Meetings are treated as Spanish by default. For another language: `transcribir_vigilante.py --una-vez --idioma en`, run with the Python in `C:\whisperx\venv`.

Built by [Kyrylo Dubilyer](https://www.linkedin.com/in/kyrylo-dubilyer), working with AI coding agents (Claude Code). Parakeet is by NVIDIA (CC-BY-4.0).
