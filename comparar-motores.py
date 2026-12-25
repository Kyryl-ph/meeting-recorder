"""Compara Whisper y Parakeet con audios en español de texto conocido (audiolibros de MLS, Facebook, CC-BY).
C:\\whisperx\\venv\\Scripts\\python.exe comparar-motores.py [numero de audios]
Mide tiempo y tasa de error por palabra (WER): palabras mal, de mas o de menos por cada 100."""
import json, re, sys, time, unicodedata, urllib.request
from pathlib import Path
N = int(sys.argv[1]) if len(sys.argv) > 1 else 20
D = Path(__file__).resolve().parent / "modelos" / "mls-es"; D.mkdir(parents=True, exist_ok=True)
idx = D / "textos.jsonl"
if not idx.exists() or len(idx.read_text(encoding="utf-8").splitlines()) < N:
    with open(idx, "w", encoding="utf-8") as f:
        for k in range(N):                       # repartidos por el conjunto, para que haya varias voces
            u = f"https://datasets-server.huggingface.co/rows?dataset=facebook%2Fmultilingual_librispeech&config=spanish&split=test&offset={k * 90}&length=1"
            r = json.load(urllib.request.urlopen(u, timeout=60))["rows"][0]
            urllib.request.urlretrieve(r["row"]["audio"][0]["src"], D / f"{r['row_idx']}.audio")
            f.write(json.dumps({"i": r["row_idx"], "t": r["row"]["transcript"]}, ensure_ascii=False) + "\n")
import transcribir_vigilante as V      # pone el modo sin conexion: por eso va despues de la descarga
import whisperx

def norm(t):
    t = "".join(c for c in unicodedata.normalize("NFD", t.lower()) if unicodedata.category(c) != "Mn" or c == "\u0303")
    return re.sub(r"[^\w\s]", " ", unicodedata.normalize("NFC", t)).split()

def errores(a, b):
    p = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        q = [i]
        for j, y in enumerate(b, 1): q.append(min(p[j] + 1, q[-1] + 1, p[j - 1] + (x != y)))
        p = q
    return p[-1]

ref = [json.loads(l) for l in idx.read_text(encoding="utf-8").splitlines()][:N]
aud = [whisperx.load_audio(str(D / f"{r['i']}.audio")) for r in ref]
seg = sum(len(a) for a in aud) / 16000
print(f"{len(ref)} audios, {seg:.0f} s", flush=True)
for motor in ("parakeet", "whisper"):
    m = V.Motor("medium", "es", 4, motor); m.motor = motor
    m.cargar(); m.idioma = "es"; m.err_al = "no se usa aqui"
    t = time.time(); hip = [" ".join(s["text"] for s in m.transcribir(a)) for a in aud]; dt = time.time() - t
    e = sum(errores(norm(r["t"]), norm(h)) for r, h in zip(ref, hip)); n = sum(len(norm(r["t"])) for r in ref)
    print(f"{V.MOTORES[motor]}: WER {100*e/n:.1f} % ({e} de {n} palabras), {dt:.0f} s, {seg/dt:.1f} veces mas rapido que el audio", flush=True)
    for r, h in list(zip(ref, hip))[:2]: print("   ref:", r["t"], "\n   sal:", h, flush=True)
