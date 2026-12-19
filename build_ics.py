#!/usr/bin/env python3
"""Erzeugt ausstellungskalender.ics aus data/ausstellungen.json.

Pro Ausstellung ein ganztägiger Termin über die gesamte Laufzeit.
Abgelaufene Ausstellungen fallen heraus.
"""
import json
import hashlib
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data" / "ausstellungen.json"
OUT = ROOT / "ausstellungskalender.ics"

LAENDER = {"DE": "Deutschland", "FR": "Frankreich", "UK": "Großbritannien",
           "NL": "Niederlande", "AT": "Österreich", "ES": "Spanien",
           "IT": "Italien", "CH": "Schweiz", "DK": "Dänemark", "BE": "Belgien", "LU": "Luxemburg", "PT": "Portugal", "SE": "Schweden", "NO": "Norwegen", "FI": "Finnland", "CZ": "Tschechien", "PL": "Polen", "HU": "Ungarn", "GR": "Griechenland", "TR": "Türkei", "IE": "Irland", "EE": "Estland", "LV": "Lettland", "LT": "Litauen", "HR": "Kroatien", "SI": "Slowenien", "RO": "Rumänien", "BG": "Bulgarien", "RS": "Serbien", "MT": "Malta", "CY": "Zypern", "IS": "Island", "MC": "Monaco"}


def esc(text):
    return (text.replace("\\", "\\\\").replace(";", "\\;")
            .replace(",", "\\,").replace("\n", "\\n"))


def fold(line):
    raw = line.encode("utf-8")
    if len(raw) <= 75:
        return line
    parts, cur = [], b""
    for ch in line:
        b = ch.encode("utf-8")
        if len(cur) + len(b) > (75 if not parts else 74):
            parts.append(cur.decode("utf-8"))
            cur = b""
        cur += b
    parts.append(cur.decode("utf-8"))
    return "\r\n ".join(parts)


def d(s):
    return date.fromisoformat(s) if s else None


def fmt(dt):
    return dt.strftime("%Y%m%d")


def event(uid, summary, day, desc, location, url, stamp, cat, end=None):
    lines = [
        "BEGIN:VEVENT",
        f"UID:{uid}@ausstellungskalender",
        f"DTSTAMP:{stamp}",
        f"DTSTART;VALUE=DATE:{fmt(day)}",
        f"DTEND;VALUE=DATE:{fmt(end or day + timedelta(days=1))}",
        f"SUMMARY:{esc(summary)}",
        f"LOCATION:{esc(location)}",
        f"DESCRIPTION:{esc(desc)}",
        f"CATEGORIES:{esc(cat)}",
        "TRANSP:TRANSPARENT",
    ]
    if url:
        lines.append(f"URL:{url}")
    lines.append("END:VEVENT")
    return [fold(l) for l in lines]



def orte_ergaenzen(items):
    """Koordinaten neuer Städte für "In meiner Nähe" in data/orte.json nachtragen (Stadtmitte, Luftlinie)."""
    pfad = ROOT / "data" / "orte.json"
    try:
        orte = json.loads(pfad.read_text(encoding="utf-8"))
    except Exception:
        orte = {}
    blpfad = ROOT / "data" / "bundeslaender.json"
    try:
        bl = json.loads(blpfad.read_text(encoding="utf-8"))
    except Exception:
        bl = {}
    fehlend = sorted({(x["stadt"], x["land"]) for x in items} - {tuple(k.split("|", 1)) for k in orte})
    bl_fehlt = sorted({x["stadt"] for x in items if x["land"] == "DE"} - set(bl))
    if not fehlend and not bl_fehlt:
        return
    try:
        import geonamescache
    except ImportError:
        import subprocess, sys
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--break-system-packages", "geonamescache"], capture_output=True)
        try:
            import geonamescache
        except ImportError:
            print("Hinweis: Koordinaten fehlen für", fehlend)
            return
    idx = {}
    for c in geonamescache.GeonamesCache(min_city_population=500).get_cities().values():
        for n in [c["name"]] + c.get("alternatenames", []):
            idx.setdefault((n.lower(), c["countrycode"]), []).append(c)
    BLNAME = {"01": "Baden-Württemberg", "02": "Bayern", "03": "Bremen", "04": "Hamburg", "05": "Hessen",
              "06": "Niedersachsen", "07": "Nordrhein-Westfalen", "08": "Rheinland-Pfalz", "09": "Saarland",
              "10": "Schleswig-Holstein", "11": "Brandenburg", "12": "Mecklenburg-Vorpommern", "13": "Sachsen",
              "14": "Sachsen-Anhalt", "15": "Thüringen", "16": "Berlin"}
    bl_rest = []
    for stadt in bl_fehlt:
        kand = []
        for teil in [stadt] + re.split(r"[/,]| am | an der |-", stadt):
            kand = idx.get((teil.strip().lower(), "DE"))
            if kand:
                break
        if kand and BLNAME.get(max(kand, key=lambda c: c["population"]).get("admin1code")):
            bl[stadt] = BLNAME[max(kand, key=lambda c: c["population"])["admin1code"]]
        else:
            bl_rest.append(stadt)
    blpfad.write_text(json.dumps(dict(sorted(bl.items())), ensure_ascii=False, indent=0) + "\n", encoding="utf-8")
    if bl_rest:
        print("Hinweis: Bitte Bundesland in data/bundeslaender.json ergänzen für", bl_rest)
    rest = []
    for stadt, land in fehlend:
        kand = []
        for teil in [stadt] + re.split(r"[/,]| am | an der ", stadt):
            kand = idx.get((teil.strip().lower(), {"UK": "GB"}.get(land, land)))
            if kand:
                break
        if kand:
            c = max(kand, key=lambda c: c["population"])
            orte[f"{stadt}|{land}"] = [round(c["latitude"], 4), round(c["longitude"], 4)]
        else:
            rest.append((stadt, land))
    pfad.write_text(json.dumps(dict(sorted(orte.items())), ensure_ascii=False, indent=0) + "\n", encoding="utf-8")
    if rest:
        print("Hinweis: Bitte Koordinaten [Breite, Länge] in data/orte.json ergänzen für", rest)

def main():
    today = date.today()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    items = json.loads(DATA.read_text(encoding="utf-8"))
    orte_ergaenzen(items)
    # Erfassungsdatum: Neue Einträge ohne "erfasst" bekommen das heutige Datum
    # (für „Neu im Kalender“ auf der Webseite).
    neu = [x for x in items if not x.get("erfasst")]
    if neu:
        for x in neu:
            x["erfasst"] = today.isoformat()
        DATA.write_text(json.dumps(items, ensure_ascii=False, indent=0) + "\n", encoding="utf-8")
    out = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//hmaltzahn//Ausstellungskalender//DE",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "X-WR-CALNAME:Kunstausstellungen DE & Europa",
        "X-WR-CALDESC:Große Kunst- und Fotografieausstellungen in Deutschland und europäischen Metropolen",
        "X-WR-TIMEZONE:Europe/Berlin",
        "REFRESH-INTERVAL;VALUE=DURATION:P1D",
        "X-PUBLISHED-TTL:P1D",
    ]
    n = 0
    for it in items:
        if it.get("dauer"):
            continue  # Dauerausstellungen stehen nur in der App, nicht im Kalender-Abo
        start, ende = d(it.get("start")), d(it.get("ende"))
        if ende and ende < today:
            continue
        key = re.sub(r"\W+", "-", f"{it['titel']}-{it['ort']}".lower())
        uid = hashlib.sha1(key.encode()).hexdigest()[:16]
        land = LAENDER.get(it["land"], it["land"])
        loc = f"{it['ausweichort']}, {land}" if it.get("ausweichort") else f"{it['ort']}, {it['stadt']}, {land}"
        lauf = (f"{start.strftime('%d.%m.%Y') if start else 'läuft bereits'}"
                f" bis {ende.strftime('%d.%m.%Y') if ende else 'auf Weiteres'}")
        icon = "📷" if it["art"] == "Fotografie" else "🎨"
        desc = (f"{it['titel']}\n{it['ort']}{' (Galerie)' if it.get('galerie') else ''}, {it['stadt']}\n"
                + (f"⚠️ Ausweichort: {it['ausweichort']}" + (f" ({it['hinweis']})" if it.get('hinweis') else "") + "\n" if it.get("ausweichort") else "")
                + f"Laufzeit: {lauf}\nSparte: {it['art']}\n"
                f"Quelle: {it.get('quelle', '')}\n"
                "Termine können sich ändern, bitte vor dem Besuch beim Museum prüfen.")
        # Ein durchgehender ganztägiger Termin über die gesamte Laufzeit.
        # Fehlt der Start, beginnt der Balken heute; fehlt das Ende, nur am Eröffnungstag.
        von = start or today
        bis = ende or von
        titel = f"{icon} {it['titel']} ({it['stadt']})"
        if not ende:
            titel += " (Ende noch offen)"
        out += event(uid, titel, von, desc, loc, it.get("quelle"), stamp, it["art"],
                     end=bis + timedelta(days=1))
        n += 1
    out.append("END:VCALENDAR")
    OUT.write_text("\r\n".join(out) + "\r\n", encoding="utf-8")
    print(f"{n} Termine aus {len(items)} Ausstellungen geschrieben -> {OUT.name}")
    einzeldateien(items, today, stamp)


def kid_hash(it):
    """Gleicher Hash wie kid() in index.html: (h*31+Codepunkt) mod 2^32, Basis 36."""
    h = 0
    for c in f"{it['titel']}|{it['ort']}":
        h = (h * 31 + ord(c)) & 0xFFFFFFFF
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    s = ""
    while True:
        h, r = divmod(h, 36)
        s = digits[r] + s
        if not h:
            return s


def einzeldateien(items, today, stamp):
    """Eine .ics-Datei pro Ausstellung unter ics/ für „In Kalender eintragen“ auf dem Handy."""
    ziel = ROOT / "ics"
    ziel.mkdir(exist_ok=True)
    neu = set()
    for it in items:
        start, ende = d(it.get("start")), d(it.get("ende"))
        von = start or today
        bis = ende or von
        h = kid_hash(it)
        art = "Fotografie" if it["art"] == "Fotografie" else "Kunst"
        desc = f"{art} · {it['ort']}, {it['stadt']}" + (f"\nAusweichort: {it['ausweichort']}" + (f" ({it['hinweis']})" if it.get('hinweis') else "") if it.get('ausweichort') else "") + (f"\n{it['quelle']}" if it.get("quelle") else "")
        lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//hmaltzahn//Ausstellungskalender//DE",
                 "CALSCALE:GREGORIAN", "METHOD:PUBLISH", "BEGIN:VEVENT",
                 f"UID:ak-{h}-{fmt(von)}@hmaltzahn.github.io", f"DTSTAMP:{stamp}",
                 f"DTSTART;VALUE=DATE:{fmt(von)}", f"DTEND;VALUE=DATE:{fmt(bis + timedelta(days=1))}",
                 f"SUMMARY:{esc(it['titel'])}", f"LOCATION:{esc(it.get('ausweichort') or it['ort'] + ', ' + it['stadt'])}",
                 f"DESCRIPTION:{esc(desc)}"]
        if it.get("quelle"):
            lines.append(f"URL:{it['quelle']}")
        lines += ["TRANSP:TRANSPARENT", "END:VEVENT", "END:VCALENDAR"]
        name = f"{h}.ics"
        (ziel / name).write_text("\r\n".join(fold(l) for l in lines) + "\r\n", encoding="utf-8")
        neu.add(name)
    for f in ziel.glob("*.ics"):
        if f.name not in neu:
            f.unlink()


if __name__ == "__main__":
    main()
