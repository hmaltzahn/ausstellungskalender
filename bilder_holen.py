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


class Verweigert(Exception):
    """Quelle ist nicht nachweislich frei nutzbar: Bild wird nicht geladen."""


def _json(url: str, **params) -> dict:
    r = requests.get(url, params=params or None, headers={"User-Agent": UA, "AIC-User-Agent": UA}, timeout=60)
    r.raise_for_status()
    return r.json()


def aic_bild_url(url: str) -> str:
    """Art Institute of Chicago: nur Werke mit is_public_domain (CC0)."""
    m = re.match(r"https://api\.artic\.edu/api/v1/artworks/(\d+)", url)
    d = _json(f"https://api.artic.edu/api/v1/artworks/{m.group(1)}", fields="image_id,is_public_domain,title")["data"]
    if not d.get("is_public_domain") or not d.get("image_id"):
        raise Verweigert(f"Art Institute of Chicago führt Werk {m.group(1)} nicht als gemeinfrei (oder ohne Bild)")
    return f"https://www.artic.edu/iiif/2/{d['image_id']}/full/1686,/0/default.jpg"


def met_bild_url(url: str) -> str:
    """Metropolitan Museum: nur Objekte, die das Met als gemeinfrei führt (isPublicDomain, Open Access CC0).

    Erlaubt sind die IIIF-Adresse collectionapi.metmuseum.org/api/collection/v1/iiif/<objektnummer>/...
    und die Werkseite www.metmuseum.org/art/collection/search/<objektnummer>.
    """
    m = (re.search(r"collectionapi\.metmuseum\.org/api/collection/v1/iiif/(\d+)/", url)
         or re.search(r"metmuseum\.org/(?:[a-z]{2}/)?art/collection/search/(\d+)", url))
    if not m:
        raise Verweigert("Met-Quelle ohne Objektnummer, Open-Access-Status nicht prüfbar "
                         "(collectionapi-IIIF-Adresse oder Werkseite /art/collection/search/<nr> verwenden)")
    d = _json(f"https://collectionapi.metmuseum.org/public/collection/v1/objects/{m.group(1)}")
    if d.get("isPublicDomain") is not True:
        raise Verweigert(f"Met führt Objekt {m.group(1)} nicht als gemeinfrei (kein Open Access)")
    if "/iiif/" in url:
        return url
    if not d.get("primaryImage"):
        raise Verweigert(f"Met-Objekt {m.group(1)} hat kein Open-Access-Bild")
    return d["primaryImage"]


def commons_pruefen(dateiname: str) -> None:
    """Datei auf Wikimedia Commons: nur gemeinfrei markierte oder CC0-Dateien."""
    d = _json("https://commons.wikimedia.org/w/api.php", action="query", titles=f"File:{dateiname}",
              prop="imageinfo", iiprop="extmetadata", format="json")
    for seite in d["query"]["pages"].values():
        meta = (seite.get("imageinfo") or [{}])[0].get("extmetadata", {})
        geschuetzt = meta.get("Copyrighted", {}).get("value", "")
        lizenz = re.sub("<[^>]+>", "", meta.get("LicenseShortName", {}).get("value", "")).strip()
        if geschuetzt == "False" or re.match(r"(?i)(public domain|pd\b|pd-|cc0)", lizenz):
            return
        raise Verweigert(f"Commons-Datei {dateiname} ist nicht als gemeinfrei markiert (Lizenz: {lizenz or 'unbekannt'})")
    raise Verweigert(f"Commons-Datei {dateiname} nicht gefunden")


def commons_dateiname(bild_url: str) -> str:
    """Dateiname aus einer upload.wikimedia.org-Adresse; nur Dateien von Commons, nie lokale Wikipedia-Dateien
    (die englische Wikipedia hält dort auch nicht freie Fair-Use-Bilder)."""
    from urllib.parse import unquote
    m = re.match(r"https://(?:upload|thumb)\.wikimedia\.org/wikipedia/commons/(?:thumb/)?[0-9a-f]/[0-9a-f]{2}/([^/?#]+)",
                 bild_url)
    if not m:
        raise Verweigert(f"Bild liegt nicht auf Wikimedia Commons: {bild_url}")
    return unquote(m.group(1))


def wikipedia_bild_url(url: str) -> str:
    """Wikipedia-Artikel über ein Werk: Hauptbild des Artikels, nur wenn es auf Commons liegt und frei ist."""
    from urllib.parse import unquote
    m = re.match(r"https://([a-z-]+)\.wikipedia\.org/wiki/(.+)", url)
    d = _json(f"https://{m.group(1)}.wikipedia.org/w/api.php", action="query", titles=unquote(m.group(2)),
              prop="pageimages", piprop="thumbnail", pithumbsize=MAX_KANTE, redirects=1, format="json")
    for seite in d["query"]["pages"].values():
        quelle = seite.get("thumbnail", {}).get("source")
        if quelle:
            commons_pruefen(commons_dateiname(quelle))
            return quelle
    raise Verweigert(f"Kein Hauptbild im Artikel {url}")


def bild_url(url: str) -> str:
    """Prüft die Quelle und liefert die Adresse der Bilddatei. Andere Quellen als diese vier werden verweigert."""
    if re.match(r"https://api\.artic\.edu/api/v1/artworks/\d+", url):
        return aic_bild_url(url)
    if re.match(r"https://(collectionapi|www|images)\.metmuseum\.org/", url) or url.startswith("https://metmuseum.org/"):
        return met_bild_url(url)
    if re.match(r"https://[a-z-]+\.wikipedia\.org/wiki/.+", url):
        return wikipedia_bild_url(url)
    if re.match(r"https://(upload|thumb)\.wikimedia\.org/", url):
        commons_pruefen(commons_dateiname(url))
        return url
    raise Verweigert(f"Bildquelle nicht erlaubt (nur Met Open Access, Art Institute of Chicago, Wikimedia Commons): {url}")


def holen(datei: Path, url: str) -> None:
    url = bild_url(url)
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


def set_in_index_kopieren(gesperrt: set[str] = frozenset()) -> None:
    """Kopiert data/kopfbilder.json als Inline-Daten in index.html, damit die Startseite das
    Bild des Tages ohne Nachladen wählt (kein kurzes Aufblitzen des Ersatzbildes).
    Nur Einträge, deren Datei vorhanden ist und deren Quelle die Prüfung bestanden hat."""
    import json
    quelle = BASIS / "data" / "kopfbilder.json"
    index = BASIS / "index.html"
    if not quelle.exists():
        return
    eintraege = [e for e in json.loads(quelle.read_text(encoding="utf-8"))
                 if (BASIS / e["datei"]).exists() and e["datei"] not in gesperrt]
    daten = json.dumps(eintraege, ensure_ascii=False, separators=(",", ":"))
    daten = daten.replace("</", "<\\/")
    text = index.read_text(encoding="utf-8")
    neu = re.sub(r"<!-- KOPFBILDER-ANFANG -->.*?<!-- KOPFBILDER-ENDE -->",
                 lambda m: f"<!-- KOPFBILDER-ANFANG -->{daten}<!-- KOPFBILDER-ENDE -->", text, flags=re.S)
    if neu != text:
        index.write_text(neu, encoding="utf-8")
        print("Bilder-Set in index.html aktualisiert")


def main() -> None:
    paare = list(dict.fromkeys(bilder_aus_index() + bilder_aus_set()))
    benutzt, gesperrt, bericht = set(), set(), []
    fehler = 0
    for src, url in paare:
        datei = BASIS / src
        benutzt.add(datei.name)
        try:
            if datei.exists():
                bild_url(url)  # auch vorhandene Bilder bei jedem Lauf erneut prüfen
                print(f"vorhanden, Quelle geprüft: {datei.name}")
                bericht.append(f"OK        {src}")
            else:
                holen(datei, url)
                bericht.append(f"GELADEN   {src}")
        except Verweigert as e:
            fehler += 1
            gesperrt.add(src)  # nicht anzeigen; vorhandene Datei bleibt, damit ein Prüffehler nichts zerstört
            print(f"VERWEIGERT {datei.name}: {e}", file=sys.stderr)
            bericht.append(f"VERWEIGERT {src}: {e}")
        except Exception as e:  # Netzfehler o. Ä.: vorhandene Datei behalten, nur melden
            fehler += 1
            if not datei.exists():
                gesperrt.add(src)
            print(f"FEHLER bei {datei.name}: {e}", file=sys.stderr)
            bericht.append(f"FEHLER    {src}: {e}")
    set_in_index_kopieren(gesperrt)
    if ORDNER.exists():
        for alt in ORDNER.glob("*.jpg"):
            if alt.name not in benutzt:
                alt.unlink()
                print(f"entfernt: {alt.name}")
    (BASIS / "data" / "bilderpruefung.txt").write_text(
        "Prüfung der Kopfbilder durch bilder_holen.py (Rechtestatus der Quelle)\n"
        "OK/GELADEN = Quelle als gemeinfrei bestätigt; VERWEIGERT = nicht nachweislich frei, Bild wird nicht\n"
        "angezeigt (vorhandene Datei bleibt bis zur Klärung liegen); FEHLER = Prüfung technisch fehlgeschlagen (vorhandene Datei bleibt).\n\n"
        + "\n".join(bericht) + "\n", encoding="utf-8")
    if fehler:
        sys.exit(1)


if __name__ == "__main__":
    main()
