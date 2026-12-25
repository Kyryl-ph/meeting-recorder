"""Vigilante de transcripcion: transcribe y diariza reuniones con Whisper (WhisperX) o Parakeet (NVIDIA), a elegir.
Todo en local y OFFLINE (no se envia nada a internet). Ejecutar con C:\\whisperx\\venv\\Scripts\\python.exe

Entrada (formato nuevo), por reunion de nombre base X, en la carpeta vigilada:
  X_yo.wav      mono, microfono (el usuario)
  X_otros.wav   mono, audio del altavoz (los demas); misma duracion que _yo (+-0,1 s)
  X.meta.json   {"participantes": int|null, "inicio": ISO, "duracion_s": float, "app": str,
                 "tasa_yo": int, "tasa_otros": int}   (se escribe AL FINAL: dispara el proceso)
Tambien se procesan WAV sueltos antiguos sin meta (esperando a que dejen de crecer).
Los _yo/_otros sin meta todavia se ignoran.

  (opcional) "idioma": "es"|"en"|... por reunion; el argumento --idioma, si se da, manda sobre el meta.
  (opcional) "motor": "whisper"|"parakeet" por reunion. Orden: --motor, meta, parakeet.

La ventana de la grabadora lo lanza con --solo X: transcribe esa reunion y se cierra. Sin --solo, vigila la carpeta.

Salida: <carpeta>\\transcripciones\\<X>.txt y .json ; si falla (tras un reintento a los 30 s): <X>.error.txt
(borrarlo para reintentar) y aviso de Windows. Al terminar bien: aviso de Windows "Transcripcion lista".
"""
import os
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

AQUI = Path(__file__).resolve().parent
LOG = AQUI / "vigilante.log"
MODELO_DIARIZACION = "pyannote/speaker-diarization-community-1"
SONDEO_S = 5
REINTENTO_S = 30
GRABANDO_S = 20          # un X_yo.wav sin meta modificado hace menos de esto = grabacion en curso
UMBRAL_RMS = 0.002      # RMS maximo por ventana de 1 s por debajo del cual la pista se considera silencio (~ -54 dBFS)
MODELOS = AQUI / "modelos"
DIR_PARAKEET, DIR_VAD = MODELOS / "parakeet-tdt-0.6b-v3", MODELOS / "silero-vad"
MOTORES = {"whisper": "Whisper", "parakeet": "Parakeet"}
# Idiomas que entiende Parakeet TDT 0.6b v3 (los detecta solo). Para otro idioma se usa Whisper.
IDIOMAS_PARAKEET = set("bg hr cs da nl en et fi fr de el hu it lv lt mt pl pt ro sk sl es sv ru uk".split())
SUF_YO, SUF_OTROS, SUF_META = "_yo", "_otros", ".meta.json"


def log(msg):
    linea = f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    try:
        print(linea, flush=True)
    except Exception:
        pass
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(linea + "\n")
    except Exception:
        pass


def instancia_unica(carpeta):
    """Mutex de Windows por carpeta. Devuelve el handle (hay que conservarlo) o None si ya hay otro vigilante."""
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        k32.CreateMutexW.restype = ctypes.c_void_p
        nombre = "Local\\ReunionesVigilante_" + hashlib.md5(str(carpeta.resolve()).lower().encode()).hexdigest()
        h = k32.CreateMutexW(None, False, nombre)
        if k32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            k32.CloseHandle(ctypes.c_void_p(h))  # si no, el candado seguiria ocupado por nosotros mismos
            return None
        return h or True
    except Exception:
        return True  # si falla el candado, no impedir el trabajo


def _toast_ps(titulo, mensaje, ruta):
    """Toast de Windows via PowerShell. Devuelve True si PowerShell termino sin error."""
    def esc(x):
        return str(x).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;").replace("'", "''")
    lanzar = ""
    if ruta:
        lanzar = ' activationType="protocol" launch="' + esc(Path(ruta).resolve().as_uri()) + '"'
    ps = ("$ErrorActionPreference='Stop';"
          "[Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime]|Out-Null;"
          "[Windows.Data.Xml.Dom.XmlDocument,Windows.Data.Xml.Dom.XmlDocument,ContentType=WindowsRuntime]|Out-Null;"
          "$x=New-Object Windows.Data.Xml.Dom.XmlDocument;"
          "$x.LoadXml('<toast" + lanzar + "><visual><binding template=\"ToastGeneric\"><text>" + esc(titulo) + "</text><text>" + esc(mensaje) + "</text></binding></visual></toast>');"
          "$t=[Windows.UI.Notifications.ToastNotification]::new($x);"
          "$id='{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe';"
          "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($id).Show($t)")
    r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", ps],
                       capture_output=True, text=True, timeout=30, creationflags=0x08000000)  # CREATE_NO_WINDOW
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout or f"codigo {r.returncode}").strip()[:200])
    return True


def _globo_bandeja(titulo, mensaje):
    """Globo de la bandeja del sistema con ctypes (Shell_NotifyIconW)."""
    import ctypes
    from ctypes import wintypes
    u32, sh = ctypes.windll.user32, ctypes.windll.shell32

    class NID(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT),
                    ("uFlags", wintypes.UINT), ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HANDLE),
                    ("szTip", wintypes.WCHAR * 128), ("dwState", wintypes.DWORD), ("dwStateMask", wintypes.DWORD),
                    ("szInfo", wintypes.WCHAR * 256), ("uVersion", wintypes.UINT), ("szInfoTitle", wintypes.WCHAR * 64),
                    ("dwInfoFlags", wintypes.DWORD)]

    u32.LoadIconW.restype = wintypes.HANDLE
    u32.LoadIconW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    u32.CreateWindowExW.restype = wintypes.HWND
    u32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HANDLE,
                                    wintypes.HANDLE, wintypes.LPVOID]
    hwnd = u32.CreateWindowExW(0, "STATIC", "vigilante", 0, 0, 0, 0, 0, None, None, None, None)
    if not hwnd:
        raise RuntimeError("no se pudo crear la ventana de la bandeja")
    nid = NID()
    nid.cbSize = ctypes.sizeof(NID)
    nid.hWnd, nid.uID = hwnd, 1
    nid.uFlags = 0x1 | 0x2 | 0x10  # NIF_MESSAGE | NIF_ICON | NIF_INFO
    nid.hIcon = u32.LoadIconW(None, 32516)  # IDI_INFORMATION
    nid.szInfo, nid.szInfoTitle, nid.dwInfoFlags = mensaje[:255], titulo[:63], 1
    if not sh.Shell_NotifyIconW(0, ctypes.byref(nid)):  # NIM_ADD
        u32.DestroyWindow(hwnd)
        raise RuntimeError("Shell_NotifyIconW fallo")
    time.sleep(6)
    sh.Shell_NotifyIconW(2, ctypes.byref(nid))  # NIM_DELETE
    u32.DestroyWindow(hwnd)
    return True


def avisar(titulo, mensaje, ruta=None):
    """Aviso de Windows: toast por PowerShell; si falla, globo de bandeja; si tampoco, solo log. Nunca lanza."""
    try:
        _toast_ps(titulo, mensaje, ruta)
        log(f"  aviso (toast): {titulo} | {mensaje}")
        return "toast"
    except Exception as e:
        log(f"  toast no disponible ({type(e).__name__}: {str(e)[:120]})")
    try:
        _globo_bandeja(titulo, mensaje)
        log(f"  aviso (globo de bandeja): {titulo} | {mensaje}")
        return "globo"
    except Exception as e:
        log(f"  globo no disponible ({type(e).__name__}: {str(e)[:120]})")
    log(f"  aviso (solo log): {titulo} | {mensaje}")
    return "log"


def grabando(carpeta):
    """True si hay un X_yo.wav modificado hace menos de GRABANDO_S s cuyo X.meta.json aun no existe."""
    try:
        for w in carpeta.glob("*" + SUF_YO + ".wav"):
            base = w.name[:-len(SUF_YO + ".wav")]
            if (carpeta / (base + SUF_META)).exists():
                continue
            try:
                if time.time() - w.stat().st_mtime < GRABANDO_S:
                    return True
            except OSError:
                pass
    except Exception:
        pass
    return False


def duracion_wav(wav):
    try:
        import wave
        with wave.open(str(wav), "rb") as f:
            return f.getnframes() / float(f.getframerate())
    except Exception:
        return None


def bajar_prioridad():
    try:
        import psutil
        psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
        return
    except Exception:
        pass
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        k32.SetPriorityClass(ctypes.c_void_p(k32.GetCurrentProcess()), 0x00004000)  # BELOW_NORMAL_PRIORITY_CLASS
    except Exception:
        pass


def es_silencio(audio):
    """True si ninguna ventana de 1 s supera el umbral de RMS (evita alucinaciones de Whisper)."""
    import numpy as np
    n = 16000
    if len(audio) == 0:
        return True
    mejor = 0.0
    for i in range(0, len(audio), n):
        v = audio[i:i + n]
        mejor = max(mejor, float(np.sqrt(np.mean(np.square(v)))))
    return mejor < UMBRAL_RMS


def elegir_motor(arg, meta, idioma):
    """Motor para esta reunion: --motor, el del meta o parakeet. Devuelve (motor, aviso o None)."""
    if (arg or meta.get("motor")) == "whisper":
        return "whisper", None
    if idioma not in IDIOMAS_PARAKEET:
        return "whisper", f"Parakeet no entiende el idioma '{idioma}'; transcrito con Whisper"
    if not (DIR_PARAKEET / "encoder-model.int8.onnx").exists() or not (DIR_VAD / "silero_vad.onnx").exists():
        return "whisper", "falta el modelo de Parakeet (descargar-parakeet.py); transcrito con Whisper"
    return "parakeet", None


def frases(tokens, tiempos, desfase, fin):
    """Une los trozos de palabra de Parakeet en frases con hora de inicio y fin: corta en . ? ! o tras 0,8 s de pausa."""
    out, act = [], None
    for i, (tok, t) in enumerate(zip(tokens, tiempos)):
        t += desfase
        sig = tiempos[i + 1] + desfase if i + 1 < len(tiempos) else fin
        nueva = tok.startswith((" ", "\u2581"))
        if act and nueva and (act["text"].rstrip().endswith((".", "?", "!")) or t - act["ult"] > 0.8):
            out.append(act)
            act = None
        if act is None:
            act = {"start": t, "end": t, "text": "", "ult": t}
        act["text"] += tok.replace("\u2581", " ")
        act["ult"] = t
        act["end"] = min(sig, t + 0.4)
    if act:
        out.append(act)
    return [{"start": float(s["start"]), "end": float(max(s["end"], s["start"] + 0.05)), "text": s["text"].strip()}
            for s in out if s["text"].strip()]


class Motor:
    """Carga los modelos una sola vez y los reutiliza. La diarizacion solo se carga si hace falta."""

    def __init__(self, modelo, idioma, hilos, fijo=None):
        self.fijo = fijo         # --motor: manda sobre todo lo demas
        self.modelo, self.idioma, self.hilos = modelo, idioma, hilos
        self.asr = self.al = self.meta_al = self.diar = None
        self.err_al = None
        self.alineados = {}      # idioma -> (modelo, meta, error)
        self.motor, self.cargado = "whisper", None
        self.pk = None
        self.diar_intentada = False
        self.diar_error = None
        self.avisos = []         # avisos de la reunion en curso (van a la cabecera del .txt)

    def poner_idioma(self, idioma):
        self.idioma = idioma
        if self.motor == "parakeet":
            return              # ya da los tiempos por palabra: no necesita alineado
        if idioma not in self.alineados:
            t = time.time()
            try:
                log(f"Cargando modelo de alineado ({idioma})...")
                import whisperx
                al, meta_al = whisperx.load_align_model(language_code=idioma, device="cpu")
                self.alineados[idioma] = (al, meta_al, None)
                log(f"  alineado listo ({time.time() - t:.0f} s)")
            except Exception as e:
                msg = f"{type(e).__name__}: {str(e)[:150]}"
                self.alineados[idioma] = (None, None, msg)
                log(f"  AVISO: alineado no disponible, sigo sin alinear ({msg})")
        self.al, self.meta_al, self.err_al = self.alineados[idioma]

    def cargar(self):
        if self.cargado == self.motor:
            return
        # solo un modelo de voz en memoria a la vez
        self.asr = self.pk = None
        self.cargado = None
        import gc
        gc.collect()
        if self.motor == "parakeet":
            self._cargar_parakeet()
            self.cargado = "parakeet"
            return
        import torch
        import whisperx
        torch.set_num_threads(self.hilos)
        t = time.time()
        if torch.cuda.is_available():  # tarjeta NVIDIA y PyTorch con CUDA; si algo falla, se sigue con la CPU
            try:
                log(f"Cargando modelo de transcripcion '{self.modelo}' (GPU, float16)...")
                self.asr = whisperx.load_model(self.modelo, "cuda", compute_type="float16", language=self.idioma)
            except Exception as e:
                log(f"  AVISO: la GPU no ha funcionado, uso la CPU ({type(e).__name__}: {str(e)[:150]})")
        if self.asr is None:
            log(f"Cargando modelo de transcripcion '{self.modelo}' (CPU, int8, {self.hilos} hilos)...")
            self.asr = whisperx.load_model(self.modelo, "cpu", compute_type="int8", language=self.idioma, threads=self.hilos)
        log(f"  transcripcion lista ({time.time() - t:.0f} s)")
        self.cargado = "whisper"

    def _cargar_parakeet(self):
        import onnx_asr
        import onnxruntime as rt
        t = time.time()
        log(f"Cargando Parakeet TDT 0.6b v3 (CPU, int8, {self.hilos} hilos)...")
        so = rt.SessionOptions()
        so.intra_op_num_threads = self.hilos
        cpu = ["CPUExecutionProvider"]
        m = onnx_asr.load_model("nemo-parakeet-tdt-0.6b-v3", str(DIR_PARAKEET), quantization="int8", sess_options=so, providers=cpu)
        self.pk = m.with_vad(onnx_asr.load_vad("silero", str(DIR_VAD), providers=cpu),
                             # fragmentos largos: con trozos de una o dos palabras confunde el idioma
                             min_silence_duration_ms=1200, speech_pad_ms=200).with_timestamps()
        log(f"  Parakeet listo ({time.time() - t:.0f} s)")

    def cargar_diarizacion(self):
        if self.diar_intentada:
            return self.diar
        self.diar_intentada = True
        t = time.time()
        try:
            log("Cargando diarizacion (pyannote, offline)...")
            from pyannote.audio import Pipeline
            self.diar = Pipeline.from_pretrained(MODELO_DIARIZACION)
            if self.diar is None:
                raise RuntimeError("Pipeline.from_pretrained devolvio None")
            log(f"  diarizacion lista ({time.time() - t:.0f} s)")
        except Exception as e:
            self.diar = None
            self.diar_error = f"{type(e).__name__}: {str(e)[:100]}"
            log(f"  AVISO: la diarizacion no cargo offline; falta el modelo (descargar-whisper.py con un token de Hugging Face). "
                f"Sigo sin separar hablantes. ({type(e).__name__}: {str(e)[:150]})")
        return self.diar

    def transcribir(self, audio):
        """Devuelve lista de segmentos {start,end,text} de un audio ya cargado (16 kHz mono)."""
        if self.motor == "parakeet":
            segs = []
            for r in self.pk.recognize(audio, sample_rate=16000, batch_size=1):
                segs += frases(r.tokens or [], r.timestamps or [], r.start, r.end)
            return segs
        import whisperx
        r = self.asr.transcribe(audio, batch_size=4, language=self.idioma)
        segs = [{"start": float(s["start"]), "end": float(s["end"]), "text": s["text"].strip()}
                for s in r["segments"] if s["text"].strip()]
        if self.al is None and segs:
            self.avisos.append(f"sin alinear por error de {self.err_al or 'modelo de alineado no disponible'}")
        if self.al is not None and segs:
            try:
                log("  alineando...")
                ra = whisperx.align(segs, self.al, self.meta_al, audio, "cpu", return_char_alignments=False)
                alin = [{"start": float(s["start"]), "end": float(s["end"]), "text": s["text"].strip()}
                        for s in ra["segments"] if s.get("start") is not None and s.get("end") is not None
                        and s["text"].strip()]
                if alin:
                    segs = alin
            except Exception as e:
                log(f"  AVISO: fallo el alineado, uso tiempos sin alinear ({type(e).__name__}: {str(e)[:150]})")
                self.avisos.append(f"sin alinear por error de {type(e).__name__}: {str(e)[:100]}")
        return segs

    def diarizar(self, audio, ajustes):
        import torch
        diar = self.cargar_diarizacion()
        if diar is None:
            return []
        log(f"  diarizando _otros ({ajustes})...")
        salida = diar({"waveform": torch.from_numpy(audio)[None, :], "sample_rate": 16000}, **ajustes)
        ann = (getattr(salida, "exclusive_speaker_diarization", None)
               or getattr(salida, "speaker_diarization", salida))
        return [{"start": float(t.start), "end": float(t.end), "hablante": h}
                for t, _, h in ann.itertracks(yield_label=True)]

    def pista(self, wav, etiqueta):
        """Carga y transcribe una pista. Devuelve (segmentos, audio, duracion) o ([], None, dur) si es silencio."""
        import whisperx
        log(f"Leyendo audio: {wav.name}")
        audio = whisperx.load_audio(str(wav))  # ffmpeg, 16 kHz mono float32: da igual la tasa nativa
        dur = len(audio) / 16000
        if es_silencio(audio):
            log(f"  {etiqueta}: practicamente silencio (RMS bajo), no se transcribe")
            return [], None, dur
        log(f"  {etiqueta}: duracion {dur:.0f} s; transcribiendo...")
        return self.transcribir(audio), audio, dur


def asignar_hablantes(segs, turnos):
    """A cada segmento, el hablante con mas solape; si no solapa con nadie, el turno mas cercano."""
    for s in segs:
        s["hablante"] = None
        if not turnos:
            continue
        acum = {}
        for t in turnos:
            ov = min(s["end"], t["end"]) - max(s["start"], t["start"])
            if ov > 0:
                acum[t["hablante"]] = acum.get(t["hablante"], 0) + ov
        if acum:
            s["hablante"] = max(acum, key=acum.get)
        else:
            medio = (s["start"] + s["end"]) / 2
            cerca = min(turnos, key=lambda t: min(abs(t["start"] - medio), abs(t["end"] - medio)))
            s["hablante"] = cerca["hablante"]


def ajustes_diarizacion(participantes):
    """Parametros de pyannote para _otros segun el numero de participantes (el usuario ya es 'Yo')."""
    if participantes is None or participantes <= 1:
        return {"min_speakers": 1, "max_speakers": 8}
    n = participantes - 1
    if participantes >= 5:
        return {"min_speakers": 2, "max_speakers": n}
    return {"num_speakers": n}


def mmss(seg):
    seg = int(max(0, seg))
    return f"{seg // 60:02d}:{seg % 60:02d}"


def unir(segs):
    """segs ya ordenados por inicio, con campo 'hablante' (etiqueta final). Junta consecutivos del mismo hablante."""
    lineas = []
    for s in segs:
        if lineas and lineas[-1]["h"] == s["hablante"]:
            lineas[-1]["texto"] += " " + s["text"]
        else:
            lineas.append({"t": s["start"], "h": s["hablante"], "texto": s["text"]})
    return "\n".join(f"[{mmss(l['t'])}] {l['h']}: {l['texto']}" for l in lineas) + "\n"


def cabecera(meta, dur, avisos=(), motor=None):
    ini = meta.get("inicio")
    try:
        ini_txt = f"{datetime.fromisoformat(str(ini)):%d/%m/%Y %H:%M}"
    except Exception:
        ini_txt = str(ini) if ini else "desconocido"
    d = meta.get("duracion_s")
    d = float(d) if isinstance(d, (int, float)) else dur
    p = meta.get("participantes")
    return (f"Reunion del {ini_txt}, duracion {mmss(d)}\n"
            f"App: {meta.get('app') or 'desconocida'}; participantes indicados: {p if p is not None else 'no indicado'}\n"
            + (f"Motor de transcripcion: {MOTORES[motor]}\n" if motor else "")
            + "".join(f"Aviso: {a}\n" for a in avisos) + "\n")


def procesar_reunion(motor, base, carpeta, meta, idioma):
    """Devuelve (texto, segmentos_json, dur)."""
    wav_yo, wav_ot = carpeta / (base + SUF_YO + ".wav"), carpeta / (base + SUF_OTROS + ".wav")
    for w in (wav_yo, wav_ot):
        if not w.exists():
            raise FileNotFoundError(f"falta {w.name}")
    motor.avisos = []
    motor.motor, av = elegir_motor(motor.fijo, meta, idioma)
    if av:
        log(f"  AVISO: {av}")
        motor.avisos.append(av)
    dm = meta.get("duracion_s")
    dest = dm if isinstance(dm, (int, float)) and not isinstance(dm, bool) else duracion_wav(wav_yo)
    if dest:
        log(f"  audio: {mmss(dest)} ({dest:.0f} s); motor {MOTORES[motor.motor]}"
            + (f"; tiempo estimado con CPU: unos {mmss(dest * 1.5)} (aprox. 1,5 veces la duracion)" if motor.motor == "whisper" else ""))
    motor.cargar()
    motor.poner_idioma(idioma)
    t0 = time.time()
    p = meta.get("participantes")
    p = p if isinstance(p, int) and not isinstance(p, bool) else None
    segs_yo, _, d1 = motor.pista(wav_yo, "yo")
    segs_ot, audio_ot, d2 = motor.pista(wav_ot, "otros")
    if abs(d1 - d2) > 0.1:
        log(f"  AVISO: duraciones distintas entre pistas (yo {d1:.2f} s, otros {d2:.2f} s)")
    for s in segs_yo:
        s["hablante"] = "Yo"
    if p == 2:
        log("sin diarizacion: 2 participantes (todo _yo = Yo, todo _otros = Otro)")
        for s in segs_ot:
            s["hablante"] = "Otro"
    else:
        etiquetas = {}
        turnos = []
        if segs_ot:
            try:
                turnos = motor.diarizar(audio_ot, ajustes_diarizacion(p))
                if motor.diar is None:
                    motor.avisos.append(f"sin hablantes por error de {motor.diar_error or 'diarizacion no disponible'}")
            except Exception as e:
                log(f"  AVISO: fallo la diarizacion en este archivo ({type(e).__name__}: {str(e)[:150]})")
                motor.avisos.append(f"sin hablantes por error de {type(e).__name__}: {str(e)[:100]}")
        asignar_hablantes(segs_ot, turnos)
        for s in sorted(segs_ot, key=lambda x: x["start"]):  # "Hablante N" por orden de aparicion
            h = s["hablante"]
            if h is None:
                s["_h"] = "Otro"
                continue
            if h not in etiquetas:
                etiquetas[h] = f"Hablante {len(etiquetas) + 1}"
            s["_h"] = etiquetas[h]
        for s in segs_ot:
            s["hablante"] = s.pop("_h")
    todos = sorted(segs_yo + segs_ot, key=lambda s: (s["start"], s["hablante"] != "Yo"))
    dur = max(d1, d2)
    log(f"  hecho en {time.time() - t0:.0f} s ({len(todos)} segmentos, hablantes: {sorted({s['hablante'] for s in todos})})")
    texto = cabecera(meta, dur, motor.avisos, motor.motor) + (unir(todos) if todos else "[00:00] (sin voz detectada)\n")
    return texto, todos, dur


def procesar_wav_suelto(motor, wav, idioma):
    """Comportamiento antiguo: un solo WAV, diarizacion automatica, 'Hablante N'."""
    motor.avisos = []
    motor.motor, av = elegir_motor(motor.fijo, {}, idioma)
    if av:
        log(f"  AVISO: {av}")
        motor.avisos.append(av)
    motor.cargar()
    motor.poner_idioma(idioma)
    t0 = time.time()
    segs, audio, dur = motor.pista(wav, "audio")
    turnos = []
    if segs and motor.cargar_diarizacion() is not None:
        try:
            turnos = motor.diarizar(audio, {})
        except Exception as e:
            log(f"  AVISO: fallo la diarizacion en este archivo ({type(e).__name__}: {str(e)[:150]})")
            motor.avisos.append(f"sin hablantes por error de {type(e).__name__}: {str(e)[:100]}")
    elif segs:
        motor.avisos.append(f"sin hablantes por error de {motor.diar_error or 'diarizacion no disponible'}")
    asignar_hablantes(segs, turnos)
    nombres = {}
    for s in segs:
        h = s.get("hablante")
        if h and h not in nombres:
            nombres[h] = f"Hablante {len(nombres) + 1}"
    for s in segs:
        s["hablante"] = nombres.get(s["hablante"], "Hablante 1" if not nombres else "Otro")
    log(f"  hecho en {time.time() - t0:.0f} s ({len(segs)} segmentos, {len(nombres)} hablantes)")
    cab = "".join(f"Aviso: {a}\n" for a in motor.avisos) + ("\n" if motor.avisos else "")
    return cab + (unir(segs) if segs else "[00:00] (sin voz detectada)\n"), segs, dur


def listar(carpeta, salida):
    """Reuniones pendientes en orden: [(base, ruta_meta|None, wav|None)]. Un .error.txt las deja fuera hasta borrarlo."""
    res = []
    def hecho(base):
        return (salida / (base + ".txt")).exists() or (salida / (base + ".error.txt")).exists()
    for m in carpeta.glob("*" + SUF_META):
        base = m.name[:-len(SUF_META)]
        if not hecho(base):
            res.append((m.stat().st_mtime, base, m, None))
    for w in carpeta.glob("*.wav"):
        if w.stem.endswith((SUF_YO, SUF_OTROS)) or (carpeta / (w.stem + SUF_META)).exists():
            continue  # pistas del formato nuevo: se esperan a su meta
        if not hecho(w.stem):
            res.append((w.stat().st_mtime, w.stem, None, w))
    res.sort(key=lambda r: (r[0], r[1]))
    return [(b, m, w) for _, b, m, w in res]


def motivo_claro(e):
    """Motivo corto y legible: ffmpeg escupe un banner enorme; nos quedamos con su ultima linea util."""
    msg = str(e)
    lineas = [l.strip() for l in msg.splitlines() if l.strip()]
    if "Failed to load audio" in msg:
        return "No se pudo leer el audio (archivo corrupto o no es un WAV valido): " + (lineas[-1] if lineas else "ffmpeg fallo")
    if isinstance(e, FileNotFoundError):
        return f"Falta un archivo: {msg}"
    return f"{type(e).__name__}: {(lineas[-1] if lineas else msg)[:200]}"


def intentar(motor, base, meta_path, wav, carpeta, salida, idioma_arg):
    """Un intento completo. Devuelve el numero de hablantes; lanza si falla."""
    if meta_path is not None:
        meta = json.loads(meta_path.read_text(encoding="utf-8-sig"))
        im = meta.get("idioma")
        idioma = idioma_arg or (im if isinstance(im, str) and im else "es")
        log(f"Reunion {base} (participantes: {meta.get('participantes')}, idioma: {idioma})")
        texto, segs, dur = procesar_reunion(motor, base, carpeta, meta, idioma)
        info = {"archivo": base, "idioma": idioma, "motor": motor.motor, "meta": meta, "duracion_s": round(dur, 1), "segmentos": segs}
    else:
        idioma = idioma_arg or "es"
        texto, segs, dur = procesar_wav_suelto(motor, wav, idioma)
        info = {"archivo": wav.name, "idioma": idioma, "motor": motor.motor, "duracion_s": round(dur, 1), "segmentos": segs}
    (salida / (base + ".json")).write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    (salida / (base + ".txt")).write_text(texto, encoding="utf-8")  # el .txt al final: marca de "terminado"
    log(f"OK -> {salida / (base + '.txt')}")
    return len({x["hablante"] for x in segs if x.get("hablante")})


def hacer(motor, base, meta_path, wav, carpeta, salida, idioma_arg=None):
    for intento in (1, 2):
        try:
            n = intentar(motor, base, meta_path, wav, carpeta, salida, idioma_arg)
            avisar(f"Transcripcion lista: {base} ({n} hablante{'s' if n != 1 else ''})",
                   "Pulsa para abrir el texto.", salida / (base + ".txt"))
            return
        except Exception as e:
            log(f"ERROR en {base} (intento {intento}/2): {type(e).__name__}: {e}")
            log(traceback.format_exc())
            if intento == 1:
                log(f"  reintento en {REINTENTO_S} s...")
                time.sleep(REINTENTO_S)
                continue
            motivo = motivo_claro(e)
            try:
                (salida / (base + ".error.txt")).write_text(
                    f"{datetime.now():%Y-%m-%d %H:%M:%S}\nLa transcripcion de '{base}' fallo dos veces (con {REINTENTO_S} s de espera entre intentos).\n"
                    f"Motivo: {motivo}\n\nDetalle tecnico:\n{traceback.format_exc()}"
                    f"\nPara reintentar, borra este archivo.\n", encoding="utf-8")
            except Exception:
                pass
            avisar(f"Fallo la transcripcion: {base}", motivo[:150], salida / (base + ".error.txt"))


def main():
    if sys.stdout is None or sys.stderr is None:      # con pythonw (sin ventana) las librerias no tienen donde escribir
        nulo = open(os.devnull, "w", encoding="utf-8")
        sys.stdout = sys.stdout or nulo
        sys.stderr = sys.stderr or nulo
    ap = argparse.ArgumentParser(description="Vigila una carpeta y transcribe cada reunion nueva con Whisper o Parakeet (offline).")
    ap.add_argument("--carpeta", default=str(AQUI / "grabaciones"))
    ap.add_argument("--modelo", default="medium")
    ap.add_argument("--motor", choices=list(MOTORES), default=None, help="fuerza el motor; si no, el del meta.json o parakeet")
    ap.add_argument("--idioma", default=None, help="fuerza el idioma para todas las reuniones; si no, el del meta.json (por defecto es)")
    ap.add_argument("--hilos", type=int, default=min(4, os.cpu_count() or 4))
    ap.add_argument("--una-vez", action="store_true", help="procesa lo pendiente y sale")
    ap.add_argument("--solo", metavar="X", default=None, help="transcribe solo la reunion X y sale")
    a = ap.parse_args()

    carpeta = Path(a.carpeta)
    carpeta.mkdir(parents=True, exist_ok=True)
    candado = instancia_unica(carpeta)
    while candado is None and a.solo:  # hay otra transcripcion en marcha: esperar turno
        time.sleep(SONDEO_S)
        candado = instancia_unica(carpeta)
    if candado is None:
        return  # ya hay otro vigilante con esta carpeta: salir en silencio
    bajar_prioridad()
    salida = carpeta / "transcripciones"
    salida.mkdir(exist_ok=True)
    if not shutil.which("ffmpeg"):
        log("AVISO: ffmpeg no esta en el PATH; whisperx.load_audio fallara.")
    log(f"{'Solo ' + a.solo + ' en' if a.solo else 'Vigilando'} {carpeta} (modelo {a.modelo}, idioma {a.idioma or 'del meta (es por defecto)'}, {a.hilos} hilos). Ctrl+C para parar.")
    motor = Motor(a.modelo, a.idioma or "es", a.hilos, a.motor)
    esperando = False
    tamanos = {}  # solo WAV sueltos antiguos: ruta -> (tamano, sondeos seguidos iguales)

    try:
        while True:
            if grabando(carpeta):
                if not esperando:
                    log("Grabacion en curso (hay un _yo.wav reciente sin meta): espero a que termine.")
                    esperando = True
                time.sleep(SONDEO_S)
                continue
            esperando = False
            lista = listar(carpeta, salida)
            if a.solo:
                for base, m, w in lista:
                    if base == a.solo:
                        hacer(motor, base, m, w, carpeta, salida, a.idioma)
                        break
                else:
                    log(f"{a.solo}: nada que hacer (ya transcrita o no existe).")
                break
            listo = None
            for base, m, w in lista:
                if m is not None:
                    try:
                        json.loads(m.read_text(encoding="utf-8-sig"))
                    except Exception:
                        if not a.una_vez and time.time() - m.stat().st_mtime < 10:
                            continue  # meta a medio escribir: esperar al siguiente sondeo
                    listo = (base, m, w)
                    break
                try:
                    tam = w.stat().st_size
                except OSError:
                    continue
                ant = tamanos.get(w)
                n = ant[1] + 1 if ant and ant[0] == tam else 0
                tamanos[w] = (tam, n)
                if a.una_vez or (n >= 2 and tam > 44):
                    listo = (base, m, w)
                    break
            if listo:
                hacer(motor, listo[0], listo[1], listo[2], carpeta, salida, a.idioma)  # uno cada vez, en orden
                continue
            if a.una_vez and not lista:
                log("Nada pendiente. Salgo (--una-vez).")
                break
            if a.una_vez:
                break  # solo quedan elementos no procesables ahora
            time.sleep(SONDEO_S)
    except KeyboardInterrupt:
        log("Parado por el usuario.")


if __name__ == "__main__":
    main()
