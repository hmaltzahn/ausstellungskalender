#!/usr/bin/env python3
"""Kopfbilder ins Repository holen.

Liest in index.html die Bilder im Block <div class="diptych"> und das Bilder-Set in data/kopfbilder.json. Jedes Bild hat
src="bilder/<datei>.jpg" (lokale Datei) und data-quelle="<URL der gemeinfreien Vorlage>".
Fehlt die lokale Datei, wird sie von data-quelle geladen, auf höchstens 1600 px
verkleinert und als JPEG gespeichert. Dateien in bilder/, die index.html nicht mehr
verwendet, werden gelöscht. Läuft als GitHub-Aktion (.github/workflows/kopfbilder.yml),
weil die Claude-Umgebung die Bildserver nicht erreicht.

So bekommen Besucher die Bilder von GitHub Pages selbst; ihre IP-Adresse geht beim
Seitenaufruf nicht an Wikimedia, Museen oder andere Dritte.
"""
import io
import re
import sys
from pathlib import Path

import requests
from PIL import Image

BASIS = Path(__file__).resolve().parent
ORDNER = BASIS / "bilder"
MAX_KANTE = 1600
UA = "Ausstellungskalender-Bildabruf/1.0 (+https://github.com/hmaltzahn/ausstellungskalender)"


def bilder_aus_index() -> list[tuple[str, str]]:
    html = (BASIS / "index.html").read_text(encoding="utf-8")
    block = re.search(r'<div class="diptych".*?</header>', html, re.S)
    if not block:
        sys.exit("Block <div class=\"diptych\"> nicht gefunden")
    paare = []
    for tag in re.findall(r"<img\b[^>]*>", block.group(0)):
        src = re.search(r'\bsrc="([^"]+)"', tag)
        quelle = re.search(r'\bdata-quelle="([^"]+)"', tag)
        if not src:
            continue
        src = src.group(1)
        if not src.startswith("bilder/"):
            sys.exit(f"Kopfbild nicht lokal eingebunden: {src} (src muss mit bilder/ beginnen)")
        if not quelle:
            sys.exit(f"Kopfbild {src} ohne data-quelle")
        paare.append((src.split("?")[0], quelle.group(1).replace("&amp;", "&")))
    return paare


def aic_bild_url(url: str) -> str:
    """Art Institute of Chicago: aus der API-Adresse eines Werks die IIIF-Bildadresse machen.

    data-quelle="https://api.artic.edu/api/v1/artworks/<id>" ist erlaubt, weil das Museum
    keine feste Bildadresse auf der Werkseite nennt. Nur Werke mit is_public_domain (CC0).
    """
    m = re.match(r"https://api\.artic\.edu/api/v1/artworks/(\d+)", url)
    if not m:
        return url
    r = requests.get(f"https://api.artic.edu/api/v1/artworks/{m.group(1)}?fields=image_id,is_public_domain,title",
                     headers={"User-Agent": UA, "AIC-User-Agent": UA}, timeout=60)
    r.raise_for_status()
    d = r.json()["data"]
    if not d.get("is_public_domain") or not d.get("image_id"):
        raise ValueError(f"Werk {m.group(1)} ist nicht gemeinfrei oder hat kein Bild")
    return f"https://www.artic.edu/iiif/2/{d['image_id']}/full/1686,/0/default.jpg"


def wikipedia_bild_url(url: str) -> str:
    """Wikipedia-Artikel über ein Werk: das Hauptbild des Artikels (liegt auf Wikimedia Commons).

    data-quelle="https://<sprache>.wikipedia.org/wiki/<Artikel>" ist erlaubt, wenn die direkte
    Bildadresse nicht bekannt ist. Nur für gemeinfreie Werke verwenden (Urheber seit über 70 Jahren tot).
    """
    m = re.match(r"https://([a-z-]+)\.wikipedia\.org/wiki/(.+)", url)
    if not m:
        return url
    from urllib.parse import unquote
    r = requests.get(f"https://{m.group(1)}.wikipedia.org/w/api.php",
                     params={"action": "query", "titles": unquote(m.group(2)), "prop": "pageimages",
                             "piprop": "thumbnail", "pithumbsize": MAX_KANTE, "redirects": 1, "format": "json"},
                     headers={"User-Agent": UA}, timeout=60)
    r.raise_for_status()
    for seite in r.json()["query"]["pages"].values():
        if seite.get("thumbnail", {}).get("source"):
            return seite["thumbnail"]["source"]
    raise ValueError(f"Kein Hauptbild im Artikel {url}")


def holen(datei: Path, url: str) -> None:
    url = wikipedia_bild_url(aic_bild_url(url))
    r = requests.get(url, headers={"User-Agent": UA, "AIC-User-Agent": UA}, timeout=60)
    r.raise_for_status()
    bild = Image.open(io.BytesIO(r.content))
    bild = bild.convert("RGB")
    bild.thumbnail((MAX_KANTE, MAX_KANTE), Image.LANCZOS)
    datei.parent.mkdir(parents=True, exist_ok=True)
    bild.save(datei, "JPEG", quality=84, progressive=True)
    print(f"geladen: {datei.name} ({bild.width}×{bild.height}, {datei.stat().st_size // 1024} KB) von {url}")


def bilder_aus_set() -> list[tuple[str, str]]:
    """Bilder-Set für den täglichen Wechsel (data/kopfbilder.json)."""
    import json
    datei = BASIS / "data" / "kopfbilder.json"
    if not datei.exists():
        return []
    return [(e["datei"], e["quelle"]) for e in json.loads(datei.read_text(encoding="utf-8"))]


def set_in_index_kopieren() -> None:
    """Kopiert data/kopfbilder.json als Inline-Daten in index.html, damit die Startseite das
    Bild des Tages ohne Nachladen wählt (kein kurzes Aufblitzen des Ersatzbildes)."""
    import json
    quelle = BASIS / "data" / "kopfbilder.json"
    index = BASIS / "index.html"
    if not quelle.exists():
        return
    daten = json.dumps(json.loads(quelle.read_text(encoding="utf-8")), ensure_ascii=False, separators=(",", ":"))
    daten = daten.replace("</", "<\\/")
    text = index.read_text(encoding="utf-8")
    neu = re.sub(r"<!-- KOPFBILDER-ANFANG -->.*?<!-- KOPFBILDER-ENDE -->",
                 lambda m: f"<!-- KOPFBILDER-ANFANG -->{daten}<!-- KOPFBILDER-ENDE -->", text, flags=re.S)
    if neu != text:
        index.write_text(neu, encoding="utf-8")
        print("Bilder-Set in index.html aktualisiert")


def main() -> None:
    set_in_index_kopieren()
    paare = bilder_aus_index() + bilder_aus_set()
    benutzt = set()
    fehler = 0
    for src, url in paare:
        datei = BASIS / src
        benutzt.add(datei.name)
        if datei.exists():
            print(f"vorhanden: {datei.name}")
            continue
        try:
            holen(datei, url)
        except Exception as e:  # ein kaputtes Bild soll das andere nicht aufhalten
            fehler += 1
            print(f"FEHLER bei {datei.name}: {e}", file=sys.stderr)
    if ORDNER.exists():
        for alt in ORDNER.glob("*.jpg"):
            if alt.name not in benutzt:
                alt.unlink()
                print(f"entfernt: {alt.name}")
    if fehler:
        sys.exit(1)


if __name__ == "__main__":
    main()
