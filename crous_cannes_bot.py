"""Bot qui surveille les logements CROUS disponibles à Cannes.

Usage :
    python crous_cannes_bot.py          # tourne en boucle
    python crous_cannes_bot.py --once   # un seul check (mode GitHub Actions)

Notifications :
    - Téléphone : appli ntfy, abonnée au topic NTFY_TOPIC.
    - PC : notification Windows + bip.
Ce script n'utilise aucun token d'IA : c'est du Python pur.
"""
import json
import os
import random
import re
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

BASE = "https://trouverunlogement.lescrous.fr"
# Zone de Cannes (coin nord-ouest, coin sud-est). Élargis-la si tu veux Mandelieu, Le Cannet...
BOUNDS = [{"lon": 6.88, "lat": 43.60}, {"lon": 7.10, "lat": 43.50}]
INTERVAL_SEC = 120  # délai entre deux checks (+ un peu d'aléatoire)
SEEN_FILE = Path(__file__).with_name("crous_seen.json")
LOG_FILE = Path(__file__).with_name("crous_bot.log")
# Nom secret du topic ntfy : fourni par le secret GitHub NTFY_TOPIC (jamais écrit dans le code).
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}


def http(url, body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = dict(UA, **({"Content-Type": "application/json"} if data else {}))
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8")


def tool_id():
    """L'id de l'outil CROUS change chaque année : on le lit sur le site."""
    m = re.search(r"tools/(\d+)/search", http(f"{BASE}/"))
    if not m:
        raise RuntimeError("id de l'outil CROUS introuvable")
    return int(m.group(1))


def fetch_offers(tid):
    body = {
        "idTool": tid, "need_aggregation": False, "page": 1, "pageSize": 100,
        "sector": None, "occupationModes": [], "location": BOUNDS,
        "residence": None, "precision": 6, "equipment": [],
        "price": {"max": 10000000}, "area": {"min": 0}, "toolMechanism": "residual",
    }
    return json.loads(http(f"{BASE}/api/fr/search/{tid}", body))["results"]["items"]


def describe(item, tid):
    rents = [m["rent"]["min"] for m in item.get("occupationModes", []) if m.get("rent")]
    rent = f"{min(rents) / 100:.0f} €" if rents else "? €"
    area = item.get("area") or {}
    return (f"{item['residence']['label']} – {item.get('label', '')} – "
            f"{area.get('min', '?')} m² – {rent}\n{BASE}/tools/{tid}/accommodations/{item['id']}")


def notify_windows(title, msg):
    print("\a", end="", flush=True)
    t, m = title.replace("'", "''"), msg.replace("'", "''")
    ps = (
        "[Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime]>$null;"
        "$x=[Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
        f"$t=$x.GetElementsByTagName('text');$t.Item(0).AppendChild($x.CreateTextNode('{t}'))>$null;"
        f"$t.Item(1).AppendChild($x.CreateTextNode('{m}'))>$null;"
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('CROUS Bot').Show([Windows.UI.Notifications.ToastNotification]::new($x))"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True)


def notify_phone(msg, url):
    """Push sur le téléphone via l'appli ntfy (abonne-toi au topic NTFY_TOPIC)."""
    if not NTFY_TOPIC:
        raise RuntimeError("NTFY_TOPIC non défini")
    req = urllib.request.Request(
        f"https://ntfy.sh/{NTFY_TOPIC}", data=msg.encode("utf-8"),
        headers={"Title": "Nouveau logement CROUS a Cannes !", "Priority": "high",
                 "Tags": "house", "Click": url},
    )
    urllib.request.urlopen(req, timeout=30)


def check(seen):
    tid = tool_id()
    offers = fetch_offers(tid)
    now = datetime.now().strftime("%H:%M:%S")
    new = [o for o in offers if str(o["id"]) not in seen]
    print(f"[{now}] {len(offers)} offre(s) à Cannes, {len(new)} nouvelle(s)")
    for o in new:
        text = describe(o, tid)
        print("  >> NOUVEAU :", text.replace("\n", "\n     "))
        if os.name == "nt":
            notify_windows("Nouveau logement CROUS à Cannes !", text.split("\n")[0])
        try:
            notify_phone(text, text.split("\n")[1])
        except Exception as e:
            print("  (notif téléphone échouée :", e, ")")
        seen.add(str(o["id"]))
    SEEN_FILE.write_text(json.dumps(sorted(seen)))


def main():
    if sys.stdout is None or "pythonw" in sys.executable.lower():
        # lancé en arrière-plan (pythonw) : on écrit dans un fichier log
        sys.stdout = sys.stderr = open(LOG_FILE, "a", encoding="utf-8", buffering=1)
    else:
        sys.stdout.reconfigure(encoding="utf-8")
    seen = set(json.loads(SEEN_FILE.read_text())) if SEEN_FILE.exists() else set()
    once = "--once" in sys.argv
    while True:
        try:
            check(seen)
        except Exception as e:
            print(f"[{datetime.now():%H:%M:%S}] erreur : {e} (nouvel essai au prochain tour)")
        if once:
            break
        time.sleep(INTERVAL_SEC + random.randint(0, 30))


if __name__ == "__main__":
    main()
