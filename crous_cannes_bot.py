"""Bot qui surveille les logements CROUS disponibles à Cannes (GitHub Actions).

Usage :
    NTFY_TOPIC=xxx python crous_cannes_bot.py   # un passage, code de sortie 1 si un e-mail est utile

Chaque passage compare les offres en ligne à celles du passage précédent
(crous_seen.json) et envoie une notification ntfy pour chaque offre apparue.
Ce script n'utilise aucun token d'IA : c'est du Python pur, sans dépendance.
"""
import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BASE = "https://trouverunlogement.lescrous.fr"
# Zone surveillée (coin nord-ouest, coin sud-est) : Cannes, La Bocca, Le Cannet,
# une partie de Mandelieu, Mougins et Vallauris.
BOUNDS = [{"lon": 6.88, "lat": 43.60}, {"lon": 7.10, "lat": 43.50}]
FRANCE = [{"lon": -5.5, "lat": 51.2}, {"lon": 9.8, "lat": 41.2}]
SEEN_FILE = Path(__file__).with_name("crous_seen.json")
# Nom secret du topic ntfy : fourni par le secret GitHub NTFY_TOPIC, jamais écrit dans le code.
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "")
MAX_BYTES = 5_000_000
ABSENCES_MAX = 3  # environ 15 min avec un passage toutes les 5 min
# Panne du site : au plus un e-mail à chacune de ces heures UTC (12h et 18h à Paris en hiver).
HEURES_RAPPEL = (11, 17)
# Fermetures annoncées par le CROUS, en UTC (17h et 9h à Paris = 16h et 8h UTC en hiver).
FERMETURES = [
    (datetime(2026, 12, 24, 16, tzinfo=timezone.utc), datetime(2026, 12, 28, 8, tzinfo=timezone.utc)),
    (datetime(2026, 12, 31, 16, tzinfo=timezone.utc), datetime(2027, 1, 4, 8, tzinfo=timezone.utc)),
]
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}


class NotificationEchouee(Exception):
    """Une offre a été trouvée mais n'a pas pu être envoyée sur le téléphone."""


def http(url, body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = dict(UA, **({"Content-Type": "application/json"} if data else {}))
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read(MAX_BYTES + 1)  # on refuse une réponse anormalement grosse
    if len(raw) > MAX_BYTES:
        raise RuntimeError(f"réponse de plus de {MAX_BYTES // 1_000_000} Mo refusée : {url}")
    return raw.decode("utf-8")


def tool_id():
    """L'id de l'outil CROUS change chaque année : on prend le plus récent affiché."""
    ids = {int(x) for x in re.findall(r"tools/(\d+)/search", http(f"{BASE}/"))}
    if not ids:
        raise RuntimeError("id de l'outil CROUS introuvable sur la page d'accueil")
    return max(ids)


def search(tid, bounds, page_size):
    body = {
        "idTool": tid, "need_aggregation": False, "page": 1, "pageSize": page_size,
        "sector": None, "occupationModes": [], "location": bounds,
        "residence": None, "precision": 6, "equipment": [],
        "price": {"max": 10000000}, "area": {"min": 0}, "toolMechanism": "residual",
    }
    data = json.loads(http(f"{BASE}/api/fr/search/{tid}", body))
    if not isinstance(data, dict) or "results" not in data:
        raise RuntimeError(f"réponse API inattendue pour l'outil {tid} : {str(data)[:100]}")
    return data["results"]


def describe(item, tid):
    rents = [m["rent"]["min"] for m in item.get("occupationModes") or [] if m.get("rent")]
    rent = f"{min(rents) / 100:.0f} €" if rents else "? €"
    area = item.get("area") or {}
    label = f"{item['residence']['label']} – {item.get('label', '')} – {area.get('min', '?')} m² – {rent}"
    return label, f"{BASE}/tools/{tid}/accommodations/{int(item['id'])}"


def notify_phone(label, url):
    if not NTFY_TOPIC:
        raise RuntimeError("secret NTFY_TOPIC non défini")
    req = urllib.request.Request(
        f"https://ntfy.sh/{NTFY_TOPIC}", data=f"{label}\n{url}".encode("utf-8"),
        headers={"Title": "Nouveau logement CROUS a Cannes !", "Priority": "high",
                 "Tags": "house", "Click": url},
    )
    urllib.request.urlopen(req, timeout=30)


def run():
    tid = tool_id()
    # Garde-fou : s'il n'y a plus aucune offre dans toute la France, l'API a sûrement changé.
    if search(tid, FRANCE, 1)["total"]["value"] == 0:
        raise RuntimeError(f"0 offre en France avec l'outil {tid} : API probablement modifiée")
    items = search(tid, BOUNDS, 200)["items"]

    # {id de l'offre: nombre de passages consécutifs où elle était absente}
    previous = json.loads(SEEN_FILE.read_text()) if SEEN_FILE.exists() else {}
    if isinstance(previous, list):  # ancien format
        previous = dict.fromkeys(previous, 0)
    current = {str(int(o["id"])) for o in items}
    new = [o for o in items if str(int(o["id"])) not in previous]
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    print(f"[{now}] outil {tid} : {len(items)} offre(s) dans la zone, {len(new)} nouvelle(s)")

    failed = set()
    for o in new:
        label, url = describe(o, tid)
        print(f"  >> NOUVEAU : {label}\n     {url}")
        try:
            notify_phone(label, url)
        except Exception as e:
            print(f"  !! notification échouée : {e}")
            failed.add(str(int(o["id"])))

    # Une offre n'est oubliée qu'après ABSENCES_MAX passages d'absence : le site la retire
    # parfois 5 min la nuit, sans que ce soit un vrai désistement. Les offres dont la
    # notification a échoué ne sont pas mémorisées, pour réessayer au prochain passage.
    seen = {i: 0 for i in current - failed}
    seen.update({i: n + 1 for i, n in previous.items() if i not in current and n + 1 < ABSENCES_MAX})
    SEEN_FILE.write_text(json.dumps(seen, sort_keys=True) + "\n")
    if failed:
        raise NotificationEchouee(f"{len(failed)} notification(s) non envoyée(s)")


def site_ferme(now):
    return any(debut <= now < fin for debut, fin in FERMETURES)


def merite_un_email(erreur, now):
    """Une alerte perdue : tout de suite. Un site en panne : seulement aux heures de rappel,
    car le CROUS ferme parfois plus tôt que prévu et un e-mail toutes les 5 min ne sert à rien."""
    if isinstance(erreur, NotificationEchouee):
        return True
    return not site_ferme(now) and now.hour in HEURES_RAPPEL and now.minute < 5


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        run()
    except Exception as e:
        print(f"ERREUR : {e}")
        if merite_un_email(e, datetime.now(timezone.utc)):
            sys.exit(1)  # le passage apparaît en échec sur GitHub, qui t'envoie un e-mail
        print("Pas d'e-mail : nouvel essai au prochain passage.")


if __name__ == "__main__":
    main()
