"""Grabadora de reuniones: graba dos pistas separadas.
  grabaciones/X_yo.wav      micro (mono, int16, frecuencia nativa)
  grabaciones/X_otros.wav   altavoz / loopback (mono, int16, frecuencia nativa)
  grabaciones/X.meta.json   se escribe AL FINAL (atomico) si se responde "Si, transcribir"; el
                            transcriptor se lanza solo para esa reunion
  grabaciones/X.meta.pendiente.json  lo mismo si se responde "Ahora no" o no hay respuesta en
                            PREGUNTA_S s: el vigilante lo ignora; Transcribir-pendientes.bat lo activa
con X = grabacion_YYYY-MM-DD_HH-MM-SS. Ambas pistas arrancan en el mismo instante y duran lo
mismo: el tiempo cuenta como reloj real (los huecos sin audio se rellenan con ceros).

Modos:  py -3 grabadora.py          manual (boton GRABAR)
        py -3 grabadora.py --auto   vigila reuniones y graba solo
Requiere: pyaudiowpatch numpy psutil pycaw
"""
import base64
import ctypes
import ctypes.wintypes
import json
import os
import queue
import re
import struct
import subprocess
import sys
import threading
import time
import tkinter as tk
import traceback
import webbrowser
from datetime import datetime

import numpy as np
import psutil
import pyaudiowpatch as pa

# ---------------------------------------------------------------- configuracion (editar aqui)
# Programas de reunion que cuentan SIEMPRE que tengan el micro abierto.
PROCESOS_REUNION = ("zoom.exe", "ms-teams.exe", "teams.exe", "webex.exe")
# Navegadores: cuentan SOLO si alguna ventana visible suya tiene un titulo de reunion.
NAVEGADORES = ("chrome.exe", "msedge.exe", "firefox.exe", "brave.exe")
PATRONES_TITULO = (
    r"^meet\b",              # Meet: "Meet - abc-defg-hij"
    r"meet\.google\.com",
    r"\bzoom\b",             # Zoom en el navegador
    r"microsoft teams",      # Teams en el navegador
)
# El Teams nuevo puede salir como msedgewebview2.exe: se sube por el proceso padre (no verificado).
WEBVIEW = "msedgewebview2.exe"
# Procesos que nunca son una reunion.
IGNORAR = ("python", "pythonw", "ffmpeg", "whisper", "claude")

SONDEO_S = 3            # cada cuantos segundos se mira si hay reunion
PARAR_SIN_CAPTURA_S = 30  # segundos sin sesion de captura (y salida inactiva) para parar
PARAR_MAXIMO_S = 120      # tope aunque la salida siga activa
MUDA_TRAS_S = 15          # segundos de reunion con una pista en cero absoluto antes de avisar
SIN_INDICAR_S = 20        # segundos sin respuesta al cuadradito antes de mostrar el aviso
PREGUNTA_S = 60         # segundos para responder a "Transcribir esta reunion?" (sin respuesta = pendiente)
MOTORES = (("parakeet", "Parakeet (CPU)"), ("whisper", "Whisper (mejor con GPU)"))  # se recuerda el ultimo en motor.txt
AYUDA_MOTORES = "https://github.com/Kyryl-ph/meeting-recorder/blob/main/README.es.md#parakeet-o-whisper"  # boton "?"
PY_TRANSCRIBIR = r"C:\whisperx\venv\Scripts\pythonw.exe"
UMBRAL_HUECO_S = 0.15   # huecos menores se consideran jitter y no se rellenan

BASE = os.path.dirname(os.path.abspath(__file__))
CARPETA = os.path.join(BASE, "grabaciones")
LOG = os.path.join(BASE, "grabadora.log")


def log(msg):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now().isoformat(timespec='seconds')} {msg}\n")
    except Exception:
        pass


# ---------------------------------------------------------------- aviso de Windows
APPID_TOAST = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"


def _globo_bandeja(titulo, texto):
    """Plan B: globo de bandeja con Shell_NotifyIconW (sin dependencias)."""
    class NID(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint32), ("hWnd", ctypes.c_void_p), ("uID", ctypes.c_uint32),
                    ("uFlags", ctypes.c_uint32), ("uCallbackMessage", ctypes.c_uint32),
                    ("hIcon", ctypes.c_void_p), ("szTip", ctypes.c_wchar * 128),
                    ("dwState", ctypes.c_uint32), ("dwStateMask", ctypes.c_uint32),
                    ("szInfo", ctypes.c_wchar * 256), ("uVersion", ctypes.c_uint32),
                    ("szInfoTitle", ctypes.c_wchar * 64), ("dwInfoFlags", ctypes.c_uint32)]
    u, sh = ctypes.windll.user32, ctypes.windll.shell32
    u.CreateWindowExW.restype = ctypes.c_void_p
    u.LoadIconW.restype = ctypes.c_void_p
    hwnd = u.CreateWindowExW(0, "STATIC", "grabadora_aviso", 0, 0, 0, 0, 0, None, None, None, None)
    n = NID()
    n.cbSize = ctypes.sizeof(NID)
    n.hWnd = hwnd
    n.uID = 1
    n.uFlags = 0x1 | 0x2 | 0x10  # NIF_MESSAGE | NIF_ICON | NIF_INFO
    n.hIcon = u.LoadIconW(None, ctypes.c_void_p(32516))  # IDI_INFORMATION
    n.szInfo = texto[:255]
    n.szInfoTitle = titulo[:63]
    n.dwInfoFlags = 1  # NIIF_INFO
    sh.Shell_NotifyIconW(0, ctypes.byref(n))  # NIM_ADD (con globo)
    time.sleep(8)
    sh.Shell_NotifyIconW(2, ctypes.byref(n))  # NIM_DELETE
    u.DestroyWindow(ctypes.c_void_p(hwnd))


def notificar(titulo, texto):
    """Aviso de Windows sin bloquear: toast con PowerShell (CREATE_NO_WINDOW); si falla, globo de
    bandeja. Devuelve el hilo (para poder esperarlo en pruebas)."""
    def esc(x):
        return x.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("'", "''")
    ps = ("[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null\n"
          "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null\n"
          "$x = New-Object Windows.Data.Xml.Dom.XmlDocument\n"
          f"$x.LoadXml('<toast><visual><binding template=\"ToastGeneric\"><text>{esc(titulo)}</text><text>{esc(texto)}</text></binding></visual></toast>')\n"
          "$t = New-Object Windows.UI.Notifications.ToastNotification $x\n"
          f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{APPID_TOAST}').Show($t)\n")
    enc = base64.b64encode(ps.encode("utf-16-le")).decode()

    def trabajo():
        try:
            r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
                                "-EncodedCommand", enc], capture_output=True, timeout=20,
                               creationflags=0x08000000)  # CREATE_NO_WINDOW
            if r.returncode == 0:
                return
            log(f"toast fallo (codigo {r.returncode}), uso globo de bandeja")
        except Exception as e:
            log(f"toast fallo: {e!r}, uso globo de bandeja")
        try:
            _globo_bandeja(titulo, texto)
        except Exception:
            log("globo de bandeja fallo: " + traceback.format_exc())
    h = threading.Thread(target=trabajo, daemon=True)
    h.start()
    return h


# ---------------------------------------------------------------- deteccion de reuniones
def sesiones_activas(flujo):
    """Nombres de proceso con sesion de audio ACTIVA. flujo 1 = captura (micro), 0 = salida.
    Devuelve None si no se puede comprobar."""
    try:
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioSessionControl2, IAudioSessionManager2
        nombres = set()
        enum = AudioUtilities.GetDeviceEnumerator()
        disp = enum.EnumAudioEndpoints(flujo, 1)  # solo dispositivos activos
        for d in range(disp.GetCount()):
            dev = disp.Item(d)
            mgr = dev.Activate(IAudioSessionManager2._iid_, CLSCTX_ALL, None).QueryInterface(IAudioSessionManager2)
            ses = mgr.GetSessionEnumerator()
            for i in range(ses.GetCount()):
                c = ses.GetSession(i)
                if c.GetState() != 1:
                    continue
                try:
                    nombre = psutil.Process(c.QueryInterface(IAudioSessionControl2).GetProcessId()).name().lower()
                except Exception:
                    continue
                if flujo == 1 and any(x in nombre for x in IGNORAR):
                    continue
                nombres.add(nombre)
        return nombres
    except Exception as e:
        log(f"sesiones_activas({flujo}) fallo: {e!r}")
        return None


def titulos_ventanas():
    """Lista (nombre_proceso, titulo) de todas las ventanas visibles."""
    u = ctypes.windll.user32
    wt = ctypes.wintypes
    res = []

    def cb(hwnd, _):
        try:
            if u.IsWindowVisible(hwnd):
                n = u.GetWindowTextLengthW(hwnd)
                if n:
                    buf = ctypes.create_unicode_buffer(n + 1)
                    u.GetWindowTextW(hwnd, buf, n + 1)
                    pid = wt.DWORD()
                    u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                    try:
                        nombre = psutil.Process(pid.value).name().lower()
                    except Exception:
                        nombre = "?"
                    res.append((nombre, buf.value))
        except Exception:
            pass
        return True

    proto = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    u.EnumWindows(proto(cb), 0)
    return res


def titulo_de_reunion(titulo):
    return any(re.search(p, titulo, re.I) for p in PATRONES_TITULO)


def _padre_en_lista(nombre):
    """Para msedgewebview2.exe: sube por los procesos padre hasta un programa de reunion."""
    try:
        cand = [p for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower() == nombre]
        for p in cand:
            q = p
            for _ in range(8):
                q = q.parent()
                if q is None:
                    break
                n = q.name().lower()
                if n in PROCESOS_REUNION:
                    return n
    except Exception:
        pass
    return None


def detectar_reunion(con_micro, ventanas=None):
    """Dado el conjunto de procesos con el micro abierto, devuelve el nombre de la app de
    reunion (o None). Para navegadores exige titulo de ventana de reunion."""
    for nombre in sorted(con_micro):
        if nombre in PROCESOS_REUNION:
            return nombre, nombre
        if nombre in NAVEGADORES:
            if ventanas is None:
                ventanas = titulos_ventanas()
            if any(n == nombre and titulo_de_reunion(t) for n, t in ventanas):
                return nombre, nombre
        elif nombre == WEBVIEW:
            padre = _padre_en_lista(nombre)
            if padre:
                return nombre, padre
    return None


# ---------------------------------------------------------------- captura
class WavMono:
    """WAV mono int16 escrito en disco bloque a bloque; la cabecera se actualiza cada pocos s."""

    def __init__(self, ruta, rate):
        self.rate = rate
        self.frames = 0
        self.f = open(ruta, "wb")
        self.f.write(self._cab(0))
        self.f.flush()
        self._sync_t = time.monotonic()

    def _cab(self, n):
        datos = n * 2
        return (b"RIFF" + struct.pack("<I", 36 + datos) + b"WAVEfmt " +
                struct.pack("<IHHIIHH", 16, 1, 1, self.rate, self.rate * 2, 2, 16) +
                b"data" + struct.pack("<I", datos))

    def escribir(self, arr):
        self.f.write(arr.tobytes())
        self.frames += len(arr)

    def ceros(self, n):
        trozo = np.zeros(min(n, self.rate), dtype=np.int16)
        while n > 0:
            k = min(n, len(trozo))
            self.escribir(trozo[:k])
            n -= k

    def sync(self):
        pos = self.f.tell()
        self.f.seek(0)
        self.f.write(self._cab(self.frames))
        self.f.seek(pos)
        self.f.flush()
        self._sync_t = time.monotonic()

    def cerrar(self):
        self.sync()
        self.f.close()


class Pista:
    """Una pista (micro o loopback) capturada con callback y escrita por su propio hilo."""

    def __init__(self, p, info, ruta, ctl=None, nombre=""):
        self.info = info
        self.ctl = ctl            # Grabadora: se consulta .pausada
        self.nombre = nombre
        self.pico = 0             # maximo absoluto de lo capturado (sin contar pausas)
        self.ultimo_cb = time.monotonic()
        self.errores_cb = 0
        self.ch = max(1, int(info["maxInputChannels"]))
        self.rate = int(info["defaultSampleRate"])
        self.q = queue.Queue()
        self.wav = WavMono(ruta, self.rate)
        self.t0 = None
        self.hilo = None
        self.stream = p.open(format=pa.paInt16, channels=self.ch, rate=self.rate, input=True,
                             input_device_index=info["index"], frames_per_buffer=1024,
                             stream_callback=self._cb, start=False)

    def _cb(self, in_data, frame_count, time_info, status):
        self.ultimo_cb = time.monotonic()
        if status:
            self.errores_cb += 1
        if self.ctl is not None and self.ctl.pausada:
            return (None, pa.paContinue)  # en pausa no se escribe audio; el hueco se rellena con ceros
        self.q.put((time.monotonic(), in_data))
        return (None, pa.paContinue)

    def _escritor(self):
        while True:
            item = self.q.get()
            if item is None:
                break
            try:
                tb, data = item
                arr = np.frombuffer(data, dtype=np.int16)
                if self.ch > 1:
                    arr = arr[:len(arr) // self.ch * self.ch].reshape(-1, self.ch).mean(axis=1).astype(np.int16)
                n = len(arr)
                if n:
                    self.pico = max(self.pico, int(arr.max()), -int(arr.min()))
                inicio = (tb - n / self.rate) - self.t0
                hueco = int(round(inicio * self.rate)) - self.wav.frames
                if hueco > UMBRAL_HUECO_S * self.rate:
                    self.wav.ceros(hueco)
                self.wav.escribir(arr)
                if time.monotonic() - self.wav._sync_t > 5:
                    self.wav.sync()
            except Exception:
                log("escritor: " + traceback.format_exc())

    def arrancar(self, t0):
        self.t0 = t0
        self.hilo = threading.Thread(target=self._escritor, daemon=True)
        self.hilo.start()
        self.stream.start_stream()

    def parar(self, t_fin):
        def cerrar_stream():
            try:
                self.stream.stop_stream()
                self.stream.close()
            except Exception:
                pass
        h = threading.Thread(target=cerrar_stream, daemon=True)
        h.start()
        h.join(timeout=3)
        self.q.put(None)
        if self.hilo:
            self.hilo.join(timeout=10)
        total = int(round((t_fin - self.t0) * self.rate))
        if total > self.wav.frames:
            self.wav.ceros(total - self.wav.frames)
        self.wav.cerrar()

    def borrar(self):
        """Para la captura, espera al escritor, cierra y elimina el WAV (para descartar)."""
        ruta = self.wav.f.name

        def cerrar_stream():
            try:
                self.stream.stop_stream()
                self.stream.close()
            except Exception:
                pass
        h = threading.Thread(target=cerrar_stream, daemon=True)
        h.start()
        h.join(timeout=3)
        self.q.put(None)
        if self.hilo:
            self.hilo.join(timeout=10)
        try:
            self.wav.f.close()
        except Exception:
            pass
        try:
            os.remove(ruta)
        except Exception:
            log("borrar wav: " + traceback.format_exc())

    def abortar(self):
        try:
            self.stream.close()
        except Exception:
            pass
        try:
            self.wav.cerrar()
        except Exception:
            pass


class Grabadora:
    def __init__(self):
        self.grabando = False
        self.p = None
        self.yo = self.otros = None
        self.base = None
        self.app = "manual"
        self.t0 = 0.0
        self.t0_reloj = None
        self.pausada = False
        self._t_pausa = 0.0
        self.t_pausado = 0.0

    def activo_s(self):
        """Segundos de reunion sin contar la pausa."""
        extra = (time.monotonic() - self._t_pausa) if self.pausada else 0.0
        return time.monotonic() - self.t0 - self.t_pausado - extra

    def pausar(self):
        if self.grabando and not self.pausada:
            self._t_pausa = time.monotonic()
            self.pausada = True
            log("Pausa")

    def reanudar(self):
        if self.grabando and self.pausada:
            self.t_pausado += time.monotonic() - self._t_pausa
            self.pausada = False
            log("Reanudada")

    def pistas_mudas(self):
        """Pistas ('Yo'/'Otros') en cero absoluto tras MUDA_TRAS_S s de reunion activa, o con el
        micro sin entregar datos."""
        if not self.grabando or self.pausada or self.activo_s() < MUDA_TRAS_S:
            return []
        res = []
        if self.yo.pico == 0 or time.monotonic() - self.yo.ultimo_cb > 5:
            res.append("Yo")
        if self.otros.pico == 0:
            res.append("Otros")
        return res

    def descartar(self):
        """Detiene y BORRA las dos pistas sin escribir meta (el vigilante no ve nada)."""
        if not self.grabando:
            return
        self.grabando = False
        self.pausada = False
        for pista in (self.yo, self.otros):
            try:
                pista.borrar()
            except Exception:
                log("descartar: " + traceback.format_exc())
        log(f"Descartada {self.base} (no grabar esta)")
        self._liberar()

    def iniciar(self, app="manual"):
        os.makedirs(CARPETA, exist_ok=True)
        self.app = app
        self.p = pa.PyAudio()  # nuevo en cada grabacion: relee los dispositivos por defecto
        self.pausada = False
        self.t_pausado = 0.0
        try:
            mic_info = self.p.get_default_input_device_info()
        except Exception as e:
            self._liberar()
            raise RuntimeError(f"No se puede abrir el micrófono: {e}")
        try:
            loop_info = self.p.get_default_wasapi_loopback()
        except Exception as e:
            self._liberar()
            raise RuntimeError(f"No se puede abrir el audio del altavoz (loopback): {e}")
        log(f"Dispositivos: micro={mic_info.get('name')!r} loopback={loop_info.get('name')!r}")
        self.base = os.path.join(CARPETA, datetime.now().strftime("grabacion_%Y-%m-%d_%H-%M-%S"))
        self.yo = self.otros = None
        try:
            self.yo = Pista(self.p, mic_info, self.base + "_yo.wav", self, "Yo")
            self.otros = Pista(self.p, loop_info, self.base + "_otros.wav", self, "Otros")
        except Exception as e:
            for x in (self.yo, self.otros):
                if x:
                    x.abortar()
            self._liberar()
            raise RuntimeError(f"No se puede abrir el audio: {e}")
        self.t0 = time.monotonic()
        self.t0_reloj = datetime.now()
        self.yo.arrancar(self.t0)
        self.otros.arrancar(self.t0)
        self.grabando = True

    def _liberar(self):
        try:
            if self.p:
                self.p.terminate()
        except Exception:
            pass
        self.p = None

    def parar(self, participantes=None):
        """Cierra las pistas y devuelve el meta (dict) SIN escribirlo: se escribe despues con
        guardar_meta() segun la respuesta a "Transcribir esta reunion?". None si no grababa."""
        if not self.grabando:
            return None
        self.grabando = False
        self.pausada = False
        t_fin = time.monotonic()
        for pista in (self.yo, self.otros):
            try:
                pista.parar(t_fin)
            except Exception:
                log("parar pista: " + traceback.format_exc())
        meta = {
            "participantes": participantes,
            "inicio": self.t0_reloj.isoformat(timespec="seconds"),
            "duracion_s": round(t_fin - self.t0, 2),
            "app": self.app,
            "tasa_yo": self.yo.rate,
            "tasa_otros": self.otros.rate,
        }
        self._liberar()
        return meta


def guardar_meta(base, meta, transcribir):
    """Escribe el meta de forma atomica. transcribir=True: X.meta.json (el vigilante transcribe);
    False: X.meta.pendiente.json (el vigilante lo ignora). Devuelve la ruta escrita."""
    ruta = base + (".meta.json" if transcribir else ".meta.pendiente.json")
    tmp = ruta + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, ruta)
    return ruta


def leer_motor():
    """Ultimo motor elegido en la ventana (motor.txt); parakeet si no hay ninguno."""
    try:
        with open(os.path.join(BASE, "motor.txt"), encoding="utf-8") as f:
            m = f.read().strip().lower()
        return m if m in dict(MOTORES) else "parakeet"
    except OSError:
        return "parakeet"


def guardar_motor(m):
    try:
        with open(os.path.join(BASE, "motor.txt"), "w", encoding="utf-8") as f:
            f.write(m)
    except Exception:
        log("guardar_motor: " + traceback.format_exc())


def lanzar_transcripcion(base):
    """Transcribe SOLO esta reunion en un proceso aparte y sin ventana, que se cierra al acabar."""
    subprocess.Popen([PY_TRANSCRIBIR, os.path.join(BASE, "transcribir_vigilante.py"), "--solo", os.path.basename(base)],
                     cwd=BASE, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=subprocess.CREATE_NO_WINDOW)


# ---------------------------------------------------------------- respaldo de otra grabadora
MUTEX_APP = "Local\\OtraGrabadora"   # lo tiene abierto el grabador de la app mientras la app esta en marcha
GRACIA_APP_S = 12                             # si la app esta abierta, se le dan estos segundos para empezar a grabar


def app_abierta():
    try:
        k = ctypes.windll.kernel32
        k.OpenMutexW.restype = ctypes.c_void_p
        h = k.OpenMutexW(0x00100000, False, MUTEX_APP)
        if h:
            k.CloseHandle(ctypes.c_void_p(h))
            return True
    except Exception:
        log("app_abierta: " + traceback.format_exc())
    return False


def app_grabando():
    """True si el grabador de la app tiene una pista a medias (*.parcial) en su carpeta. Solo cuenta con la app abierta."""
    if not app_abierta():
        return False
    try:
        for p in psutil.process_iter(["cmdline"]):
            c = p.info["cmdline"] or []
            if "hn.grabadora_auto" in c and "--destino" in c:
                destino = c[c.index("--destino") + 1]
                if any(n.endswith("_yo.wav.parcial") for n in os.listdir(destino)):
                    return True
    except Exception:
        log("app_grabando: " + traceback.format_exc())
    return False


def decidir_respaldo(abierta, grabando_app, segundos_detectada, ya_la_grabo_la_app=False):
    """'ceder' (graba la app), 'esperar' (se le da margen), 'respetar' (en la app abierta se ha parado o descartado esta
    reunion: no se graba) o 'grabar' (graba el respaldo)."""
    if grabando_app:
        return "ceder"
    if abierta and ya_la_grabo_la_app:
        return "respetar"
    if abierta and segundos_detectada < GRACIA_APP_S:
        return "esperar"
    return "grabar"


# ---------------------------------------------------------------- operativa
def instancia_unica(modo):
    """Mutex con nombre; devuelve el handle o None si ya hay otra instancia en el mismo modo."""
    k = ctypes.windll.kernel32
    k.CreateMutexW.restype = ctypes.c_void_p
    h = k.CreateMutexW(None, False, f"Local\\ReunionesGrabadora_{modo}")
    if k.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        return None
    return h


def sin_foco(root):
    """Ventana siempre visible que no roba el foco del teclado (WS_EX_NOACTIVATE)."""
    try:
        root.update_idletasks()
        u = ctypes.windll.user32
        hwnd = u.GetParent(root.winfo_id()) or root.winfo_id()
        est = u.GetWindowLongW(hwnd, -20)
        u.SetWindowLongW(hwnd, -20, est | 0x08000000 | 0x00000008)  # NOACTIVATE | TOPMOST
    except Exception:
        log("sin_foco: " + traceback.format_exc())


def main():
    respaldo = "--respaldo" in sys.argv      # automatica, pero otra grabadora tiene prioridad
    auto = respaldo or "--auto" in sys.argv
    mutex = instancia_unica("respaldo" if respaldo else "auto" if auto else "manual")
    if mutex is None:
        return
    g = Grabadora()

    root = tk.Tk()
    root.title("Grabadora")
    root.resizable(False, False)
    root.attributes("-topmost", True)
    ancho, alto = 360, 310
    root.geometry(f"{ancho}x{alto}+{root.winfo_screenwidth() - ancho - 20}+{root.winfo_screenheight() - alto - 70}")

    est = {"part": None, "proc": None, "ultimo_cap": 0.0, "bloq": set(), "reintento": 0.0,
           "oculta_id": None, "mudas": (), "pregunta": None}
    titulo = tk.StringVar(value="")
    tiempo = tk.StringVar(value="00:00")
    aviso = tk.StringVar(value="")
    alerta = tk.StringVar(value="")       # aviso rojo
    sin_indicar = tk.StringVar(value="")  # aviso de participantes sin indicar

    lbl_titulo = tk.Label(root, textvariable=titulo, wraplength=330, justify="left", font=("Segoe UI", 10, "bold"))
    fila = tk.Frame(root)
    botones = {}

    def actualizar_sin_indicar():
        """Aviso 'Sin indicar' si pasan SIN_INDICAR_S s sin elegir; desaparece al elegir un numero."""
        if g.grabando and est["part"] is None and g.activo_s() + g.t_pausado >= SIN_INDICAR_S:
            sin_indicar.set("Sin indicar: se diarizará con número automático")
        else:
            sin_indicar.set("")

    def elegir(valor):
        est["part"] = valor
        for k, b in botones.items():
            b.config(relief="sunken" if k == valor else "raised", bg="#f1c40f" if k == valor else "#eeeeee")
        actualizar_sin_indicar()

    for etiqueta, valor in (("2", 2), ("3", 3), ("4", 4), ("5+", 5), ("No sé", None)):
        b = tk.Button(fila, text=etiqueta, width=5, font=("Segoe UI", 11, "bold"), bg="#eeeeee",
                      command=lambda v=valor: elegir(v))
        b.pack(side="left", padx=3)
        botones[valor] = b
    fila_pie = tk.Frame(root)
    lbl_tiempo = tk.Label(fila_pie, textvariable=tiempo, font=("Segoe UI", 16, "bold"))
    lbl_tiempo.pack(side="left", padx=10)
    btn_parar = tk.Button(fila_pie, text="PARAR", font=("Segoe UI", 12, "bold"), bg="#c0392b", fg="white",
                          command=lambda: detener(manual=True))
    btn_parar.pack(side="right", padx=10)
    btn_pausa = tk.Button(fila_pie, text="Pausa", font=("Segoe UI", 10), width=9,
                          command=lambda: alternar_pausa())
    btn_pausa.pack(side="right", padx=4)
    fila_extra = tk.Frame(root)
    btn_descartar = tk.Button(fila_extra, text="No grabar esta", font=("Segoe UI", 10), bg="#eeeeee",
                              command=lambda: descartar())
    btn_descartar.pack(side="left")
    lbl_nota = tk.Label(root, text="Avisa a los asistentes de que se graba.", font=("Segoe UI", 8),
                        fg="#777777", justify="left")
    lbl_part = tk.Label(root, textvariable=sin_indicar, wraplength=330, justify="left", fg="#8a6d00",
                        font=("Segoe UI", 9))
    lbl_alerta = tk.Label(root, textvariable=alerta, wraplength=330, justify="left", fg="white", bg="#c0392b",
                          font=("Segoe UI", 10, "bold"))
    lbl_aviso = tk.Label(root, textvariable=aviso, wraplength=330, justify="left", fg="#555555")
    fila_pregunta = tk.Frame(root)
    lbl_pregunta = tk.Label(fila_pregunta, text="¿Transcribir esta reunión?", font=("Segoe UI", 12, "bold"))
    lbl_pregunta.pack(pady=(4, 6))
    fila_pbtn = tk.Frame(fila_pregunta)
    fila_pbtn.pack()
    tk.Button(fila_pbtn, text="Sí, transcribir", font=("Segoe UI", 13, "bold"), bg="#27ae60", fg="white",
              width=14, height=2, command=lambda: resolver_pregunta(motor_elegido.get())).pack(side="left", padx=5)
    tk.Button(fila_pbtn, text="Ahora no", font=("Segoe UI", 13, "bold"), bg="#eeeeee",
              width=10, height=2, command=lambda: resolver_pregunta(None)).pack(side="left", padx=5)
    motor_elegido = tk.StringVar(value=leer_motor())
    fila_motor = tk.Frame(fila_pregunta)
    fila_motor.pack(pady=(10, 0), anchor="w", padx=5)
    tk.Label(fila_motor, text="Motor:", font=("Segoe UI", 10, "bold")).grid(row=0, column=0, sticky="w")
    for i, (clave, nombre) in enumerate(MOTORES):
        tk.Radiobutton(fila_motor, text=nombre, value=clave, variable=motor_elegido, font=("Segoe UI", 10),
                       command=lambda: guardar_motor(motor_elegido.get())).grid(row=i, column=1, sticky="w", padx=(6, 0))
    tk.Button(fila_motor, text="?", font=("Segoe UI", 10, "bold"), width=3, bg="#eeeeee", cursor="hand2",
              command=lambda: webbrowser.open(AYUDA_MOTORES)).grid(row=0, column=2, rowspan=2, padx=(14, 0))
    btn_grabar = tk.Button(root, text="GRABAR", font=("Segoe UI", 20, "bold"), bg="#27ae60", fg="white",
                           command=lambda: empezar("manual"))

    def mostrar_panel(on):
        for w in (lbl_titulo, fila, fila_pie, fila_extra, lbl_part, lbl_nota, lbl_alerta, fila_pregunta):
            w.pack_forget()
        if on:
            lbl_titulo.pack(pady=(10, 6), padx=10, anchor="w")
            fila.pack(pady=4)
            fila_pie.pack(pady=6, fill="x")
            if auto:
                fila_extra.pack(padx=10, anchor="w")
            lbl_part.pack(padx=10, anchor="w")
            lbl_nota.pack(padx=10, anchor="w")
            lbl_alerta.pack(padx=10, pady=(4, 0), fill="x")
        elif alerta.get():
            lbl_alerta.pack(padx=10, pady=(6, 0), fill="x")
        lbl_aviso.pack_forget()
        btn_grabar.pack_forget()
        if not on and est["pregunta"]:
            fila_pregunta.pack(padx=10, pady=(6, 4))
        elif not on and not auto:
            btn_grabar.pack(expand=True, fill="both", padx=15, pady=(15, 5))
        lbl_aviso.pack(pady=(0, 8), padx=10, anchor="w")

    def mostrar():
        root.deiconify()
        root.lift()
        if auto:
            sin_foco(root)

    def revisar_pistas():
        """Aviso rojo (y log) si una pista sigue muda; se quita solo si vuelve el sonido."""
        mudas = tuple(g.pistas_mudas())
        if mudas != est["mudas"]:
            est["mudas"] = mudas
            if mudas:
                alerta.set(" y ".join(f"La pista {m} está muda" for m in mudas))
                log(f"AVISO pista muda: {', '.join(mudas)} tras {int(g.activo_s())} s de reunion activa")
            else:
                alerta.set("")
                log("Las pistas vuelven a tener sonido")

    def alternar_pausa():
        if not g.grabando:
            return
        if g.pausada:
            g.reanudar()
            btn_pausa.config(text="Pausa", bg="#f0f0f0")
            aviso.set("")
        else:
            g.pausar()
            btn_pausa.config(text="Reanudar", bg="#f1c40f")
            aviso.set("En pausa: no se graba audio (el tiempo sigue contando).")

    def tick():
        if g.grabando:
            s = int(time.monotonic() - g.t0)
            tiempo.set(f"{s // 3600:d}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60:02d}:{s % 60:02d}")
            try:
                revisar_pistas()
                actualizar_sin_indicar()
            except Exception:
                log("tick: " + traceback.format_exc())
            root.after(500, tick)

    def empezar(app):
        if est["pregunta"]:
            resolver_pregunta(None, "reunion nueva")  # la pregunta pendiente queda sin transcribir
        if est["oculta_id"]:
            try:
                root.after_cancel(est["oculta_id"])
            except Exception:
                pass
            est["oculta_id"] = None
        est["part"] = None
        est["mudas"] = ()
        alerta.set("")
        sin_indicar.set("")
        elegir(None)
        aviso.set("")
        btn_pausa.config(text="Pausa", bg="#f0f0f0")
        try:
            g.iniciar(app)
        except Exception as e:
            log(f"Error al iniciar ({app}): {e}\n{traceback.format_exc()}")
            est["reintento"] = time.monotonic() + 60
            titulo.set("")
            alerta.set(f"Error: {e}")
            mostrar_panel(False)
            aviso.set("Más detalle en grabadora.log")
            mostrar()
            return
        log(f"Grabando ({app}) en {g.base}")
        titulo.set(f"Reunión detectada ({app}). ¿Cuántos participantes sois, contigo?" if auto
                   else "Grabando. ¿Cuántos participantes sois, contigo?")
        mostrar_panel(True)
        mostrar()
        tick()

    def programar_fin(ms):
        def fin():
            est["oculta_id"] = None
            if not g.grabando and not est["pregunta"]:
                if auto:
                    root.withdraw()
                else:
                    aviso.set("")
        est["oculta_id"] = root.after(ms, fin)

    def resolver_pregunta(motor, motivo="respuesta"):
        """motor: con cual se transcribe ahora (X.meta.json y se lanza). None = Ahora no o sin respuesta (pendiente)."""
        pr = est["pregunta"]
        if not pr:
            return
        est["pregunta"] = None
        try:
            root.after_cancel(pr["timer"])
        except Exception:
            pass
        txt = pr["txt"]
        transcribir = motor is not None
        if transcribir:
            pr["meta"]["motor"] = motor
        try:
            ruta = guardar_meta(pr["base"], pr["meta"], transcribir)
            log(f"Guardado {pr['base']} participantes={pr['meta']['participantes']} duracion={pr['dur']:.0f}s "
                f"transcribir={motor or 'no'} ({motivo}) -> {os.path.basename(ruta)}")
            if transcribir:
                try:
                    lanzar_transcripcion(pr["base"])
                    msg = visto = f"Reunión guardada ({txt}). Transcribiendo con {motor.capitalize()}: te aviso al terminar."
                except Exception:
                    log("lanzar_transcripcion: " + traceback.format_exc())
                    msg = visto = f"Reunión guardada ({txt}), pero no se pudo abrir el transcriptor"
                    alerta.set(msg)
            else:
                msg = f"Reunión guardada ({txt}), pendiente de transcribir"
                visto = "Guardada sin transcribir"
            notificar("Grabadora", msg)
        except Exception as e:
            log("Error al guardar meta: " + traceback.format_exc())
            msg = visto = f"Error al guardar: {e}"
            alerta.set(msg)
        titulo.set("")
        mostrar_panel(False)
        aviso.set(visto)
        mostrar()
        programar_fin(6000)

    def detener(manual=False):
        if not g.grabando:
            return
        if manual and est["proc"]:
            est["bloq"].add(est["proc"])  # no volver a disparar hasta que la app suelte el micro
        dur = time.monotonic() - g.t0
        mudas_fin = est["mudas"]
        base = g.base
        meta = None
        txt = ""
        msg = ""
        try:
            meta = g.parar(est["part"])
            minutos = int(round(dur / 60))
            txt = f"{minutos} min" if minutos >= 1 else "menos de 1 min"
        except Exception as e:
            log("Error al parar: " + traceback.format_exc())
            msg = f"Error al guardar: {e}"
            alerta.set(msg)
        est["proc"] = None
        est["mudas"] = ()
        if mudas_fin:
            alerta.set(" y ".join(f"La pista {m} estuvo muda" for m in mudas_fin))
        elif not msg.startswith("Error"):
            alerta.set("")
        sin_indicar.set("")
        if est["oculta_id"]:
            try:
                root.after_cancel(est["oculta_id"])
            except Exception:
                pass
            est["oculta_id"] = None
        if meta is None:
            mostrar_panel(False)
            titulo.set("")
            aviso.set(msg)
            mostrar()
            programar_fin(6000)
            return
        log(f"Parada {base}: preguntando si transcribir (max {PREGUNTA_S} s)")
        est["pregunta"] = {"meta": meta, "base": base, "dur": dur, "txt": txt, "timer": None}
        est["pregunta"]["timer"] = root.after(PREGUNTA_S * 1000, lambda: resolver_pregunta(None, "sin respuesta"))
        titulo.set("")
        mostrar_panel(False)
        aviso.set(f"Reunión grabada ({txt}). Sin respuesta en {PREGUNTA_S} s: queda sin transcribir.")
        mostrar()

    def descartar():
        """'No grabar esta': para y borra las pistas, sin meta, y no vuelve a disparar para esta
        reunion mientras la app mantenga el micro abierto."""
        if not g.grabando:
            return
        if est["proc"]:
            est["bloq"].add(est["proc"])  # se libera solo cuando la app suelta el micro (vigilar)
        g.descartar()
        est["proc"] = None
        est["mudas"] = ()
        alerta.set("")
        sin_indicar.set("")
        mostrar_panel(False)
        titulo.set("")
        aviso.set("Descartada: no se ha guardado nada.")
        mostrar()

        def fin():
            est["oculta_id"] = None
            if not g.grabando:
                if auto:
                    root.withdraw()
                else:
                    aviso.set("")
        est["oculta_id"] = root.after(5000, fin)

    def vigilar():
        try:
            capt = sesiones_activas(1)
            ahora = time.monotonic()
            if not g.grabando:
                if capt is not None:
                    est["bloq"] &= capt
                    if ahora >= est["reintento"]:
                        r = detectar_reunion(capt - est["bloq"])
                        if respaldo:
                            if est.get("de_la_app") and est["de_la_app"] not in capt:
                                est["de_la_app"] = None     # esa reunion ya ha soltado el micro
                            # diagnostico: cada cambio de quien usa el micro (sin anotar titulos de ventana)
                            foto = (tuple(sorted(capt)), bool(r))
                            if foto != est.get("foto"):
                                est["foto"] = foto
                                log(f"Micro en uso por: {', '.join(foto[0]) or 'nadie'} | reconocida como reunion: {'si' if r else 'no'}")
                            if not r:
                                est["detectada"] = None
                            else:
                                est["detectada"] = est.get("detectada") or ahora
                                d = decidir_respaldo(app_abierta(), app_grabando(), ahora - est["detectada"],
                                                     est.get("de_la_app") == r[0])
                                if d == "ceder":
                                    est["de_la_app"] = r[0]
                                if d != est.get("decision"):
                                    est["decision"] = d
                                    log(f"Respaldo: reunion en {r[1]} -> {d}")
                                if d != "grabar":
                                    r = None
                        if r:
                            est["proc"] = r[0]
                            est["ultimo_cap"] = ahora
                            empezar(r[1])
                            if not g.grabando:
                                est["proc"] = None
            elif respaldo and app_grabando():
                log("Respaldo: la app ya esta grabando; cierro mi parte")
                est["de_la_app"] = est["proc"]
                est["detectada"] = None
                detener()
            elif capt is not None and est["proc"]:
                if est["proc"] in capt:
                    est["ultimo_cap"] = ahora
                else:
                    sin = ahora - est["ultimo_cap"]
                    if sin >= PARAR_SIN_CAPTURA_S:
                        sal = sesiones_activas(0)
                        if sal is None or est["proc"] not in sal or sin >= PARAR_MAXIMO_S:
                            detener()
        except Exception:
            log("vigilar: " + traceback.format_exc())
        root.after(SONDEO_S * 1000, vigilar)

    mostrar_panel(False)
    if auto:
        root.withdraw()
        root.after(1000, vigilar)
    def cerrar_ventana():
        if not auto:
            detener()
            resolver_pregunta(None, "cierre de la ventana")
            root.destroy()
            return
        # En automatico la X nunca apaga la vigilancia. Grabando, no hace nada mas que avisar.
        if g.grabando:
            log("X pulsada mientras graba: se sigue grabando")
            aviso.set("La grabación sigue. Para pararla usa PARAR o «No grabar esta».")
            if not lbl_aviso.winfo_ismapped():
                lbl_aviso.pack(pady=(4, 8), padx=10, anchor="w")
            return
        resolver_pregunta(None, "cierre de la ventana")
        log("Ventana cerrada con la X: la grabadora sigue vigilando")
        root.withdraw()

    root.protocol("WM_DELETE_WINDOW", cerrar_ventana)
    root.mainloop()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        log("Fallo fatal: " + traceback.format_exc())
        raise
