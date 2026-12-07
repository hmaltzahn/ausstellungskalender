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
           "IT": "Italien", "CH": "Schweiz", "DK": "Dänemark", "BE": "Belgien", "LU": "Luxemburg", "PT": "Portugal", "SE": "Schweden", "NO": "Norwegen", "FI": "Finnland", "CZ": "Tschechien", "PL": "Polen", "HU": "Ungarn", "GR": "Griechenland", "TR": "Türkei", "IE": "Irland", "EE": "Estland", "LV": "Lettland", "LT": "Litauen", "HR": "Kroatien", "SI": "Slowenien", "RO": "Rumänien", "BG": "Bulgarien", "RS": "Serbien", "MT": "Malta", "CY": "Zypern", "IS": "Island"}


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


def main():
    today = date.today()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    items = json.loads(DATA.read_text(encoding="utf-8"))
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
        start, ende = d(it.get("start")), d(it.get("ende"))
        if ende and ende < today:
            continue
        key = re.sub(r"\W+", "-", f"{it['titel']}-{it['ort']}".lower())
        uid = hashlib.sha1(key.encode()).hexdigest()[:16]
        land = LAENDER.get(it["land"], it["land"])
        loc = f"{it['ort']}, {it['stadt']}, {land}"
        lauf = (f"{start.strftime('%d.%m.%Y') if start else 'läuft bereits'}"
                f" bis {ende.strftime('%d.%m.%Y') if ende else 'auf Weiteres'}")
        icon = "📷" if it["art"] == "Fotografie" else "🎨"
        desc = (f"{it['titel']}\n{it['ort']}, {it['stadt']}\n"
                f"Laufzeit: {lauf}\nSparte: {it['art']}\n"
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


if __name__ == "__main__":
    main()
