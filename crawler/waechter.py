#!/usr/bin/env python3
"""Zuarbeiter für die Recherche des Ausstellungskalenders.

Läuft täglich als GitHub Action und schreibt Ergebnisse nach crawler/:
  1. Änderungswächter: Ausstellungsseiten der bekannten Häuser abrufen und
     merken, welche sich seit dem letzten Abruf geändert haben.
  2. Link-Prüfer: Links hinter „Mehr Informationen“ (Feld quelle) testen.
  3. Kalender-Feeds und strukturierte Daten: maschinenlesbare Termine
     (schema.org-Events in JSON-LD, verlinkte .ics-Kalender) als Vorschläge sammeln.

Der Wächter trägt NICHTS selbst in data/ausstellungen.json ein. Er legt nur
Listen an, die die Claude-Recherche (siehe anleitung_recherche.txt) abarbeitet.
"""
from __future__ import annotations

import hashlib
import html as htmlmod
import json
import re
import sys
import time
import unicodedata
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib import robotparser
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "ausstellungen.json"
HAEUSER = ROOT / "data" / "haeuser.json"
OUT = ROOT / "crawler"
ZUSTAND = OUT / "zustand.json"
BERICHT_JSON = OUT / "bericht.json"
BERICHT_TXT = OUT / "bericht.txt"

UA = ("Ausstellungskalender-Bot/1.0 (+https://hmaltzahn.github.io/ausstellungskalender/impressum.html; "
      "nicht-kommerzieller Kunstkalender, 1 Abruf pro Seite und Tag)")
TIMEOUT = 25
PAUSE_PRO_HOST = 2.0          # Sekunden zwischen zwei Abrufen beim selben Server
MAX_SEITEN = 1500             # Sicherheitsgrenze pro Lauf
TOT_NACH = 2                  # so viele Fehlschläge in Folge, bis ein Link als tot gilt
FENSTER_TAGE = 16             # Änderungen der letzten 16 Tage gelten als offen

HEUTE = date.today()


# ---------------------------------------------------------------- Hilfsfunktionen
def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s or "").lower().replace("ß", "ss"))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def lade_json(pfad: Path, leer):
    try:
        return json.loads(pfad.read_text(encoding="utf-8"))
    except Exception:
        return leer


def schreibe_json(pfad: Path, obj) -> None:
    pfad.write_text(json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def aktuell(x: dict) -> bool:
    return not x.get("ende") or x["ende"] >= HEUTE.isoformat()


def uebersicht_aus(url: str) -> str:
    """Vermutete Übersichtsseite eines Hauses aus dem Link einer einzelnen Ausstellung ableiten:
    /ausstellungen/jeff-wall/ -> /ausstellungen/ ; sehr kurze Pfade -> Startseite."""
    u = urlparse(url)
    teile = [t for t in u.path.split("/") if t]
    if len(teile) >= 2:
        pfad = "/" + "/".join(teile[:-1]) + "/"
    elif len(teile) == 1 and not re.search(r"\.(html?|php|aspx?)$", teile[0]):
        pfad = "/" + teile[0] + "/"
    else:
        pfad = "/"
    return f"{u.scheme}://{u.netloc}{pfad}"


FREMDPORTALE = re.compile(
    r"(^|\.)(fadmagazine|artsy|e-flux|artforum|artnet|artnews|monopol-magazin|kunstforum|weltkunst|"
    r"artmapp|art-in-berlin|kunstaspekte|museumsportal-berlin|museumsufer|kulturportal|stadtportal|"
    r"eventim|tiqets|getyourguide|reservix|ticketmaster|ticketcorner|museum-?pass|museumskarte|museumcard|"
    r"museumsjaarkaart|museumkaart|paris-?museum-?pass|visit[a-z-]*|tourismus|tourism|wikipedia|"
    r"facebook|instagram|x|twitter|youtube|google|tripadvisor|timeout|belspo|europeana|kunstkalender|"
    r"artrabbit|galleriesnow|ocula|contemporaryartdaily|photoworks|lensculture|artlovers|arte|indexberlin|"
    r"artatberlin|secretldn|parisjetaime|sortiraparis|muenchen|in-muenchen|museen-in-bayern|whichmuseum|codart|"
    r"denhaag|jds|agendaculturel|offi|esmadrid|bonart|prague|hungaryunlocked|pap|surtdecasa|artdaily|"
    r"mynewsdesk|cision|creativeaustria|tips|lepetitjournal|iberdrola|artfund|thisisathens|lifo|"
    r"explorenicecotedazur|cotedazurfrance|countryandtownhouse|brusselstimes|vrt|museums)\.[a-z.]+$", re.I)


def host(url: str) -> str:
    return urlparse(url).netloc.lower().split(":")[0].removeprefix("www.")


def fremdportal(h: str) -> bool:
    return bool(FREMDPORTALE.search(h))


def gleiche_website(a: str, b: str) -> bool:
    """a und b gehören zur selben Website (auch Subdomains, z. B. shop.museum.de zu museum.de)."""
    if not a or not b:
        return False
    return a == b or a.endswith("." + b) or b.endswith("." + a)


STOPP = set("""der die das und oder mit von vom zum zur den dem des ein eine einer im in am an auf aus bei für fur
über uber unter nach vor bis zwischen als wie the and of a an in on at to from for with by
les la le des du et de un une au aux el los las y del con il lo gli e di da dei delle het een van en
ausstellung exhibition exposition mostra tentoonstelling retrospektive retrospective works werke
neue new jahre years sammlung collection photography fotografie kunst art""".split())


def stichwoerter(titel: str) -> list[str]:
    """Aussagekräftige Wörter aus dem Ausstellungstitel (vor allem Künstlernamen)."""
    w = [t for t in norm(titel).split() if len(t) >= 4 and t not in STOPP and not t.isdigit()]
    return list(dict.fromkeys(w))[:8]


TICKET = re.compile(r"warenkorb|in den warenkorb|zur kasse|checkout|add to (cart|basket)|your basket|"
                    r"zeitfenster(ticket)?|time ?slot|ticket kaufen|buy tickets?|billet(terie)?|"
                    r"tarif r[eé]duit|kaartverkoop|anzahl tickets", re.I)


def link_verdacht(x: dict, url: str, r: dict, haeuser: dict) -> list[str]:
    """Gründe, warum ein funktionierender Link vermutlich NICHT zur Ausstellungsseite des Museums führt."""
    gruende = []
    ziel = r.get("final") or url
    h = host(ziel)
    haus = haeuser.get(f"{x['ort']}|{x['stadt']}", {})
    web = haus.get("website")
    if fremdportal(h):
        gruende.append(f"fremde Adresse ({h}): Magazin, Portal, Ticket- oder Pass-Seite statt Museumsseite")
    elif web and not gleiche_website(h, web):
        gruende.append(f"fremde Adresse ({h}), Website des Hauses ist {web}")
    pfad = urlparse(ziel).path.strip("/")
    if not pfad or re.fullmatch(r"(de|en|fr|it|nl|es|index\.html?|home|start)", pfad, re.I):
        gruende.append("führt nur auf die Startseite, nicht auf die Ausstellungsseite")
    html = r.get("html") or ""
    if html:
        soup = BeautifulSoup(html, "html.parser")
        titel_tag = soup.title.get_text(" ") if soup.title else ""
        text = norm(titel_tag + " " + inhalt(html))
        sw = stichwoerter(x["titel"])
        if sw and not any(w in text for w in sw) and "führt nur auf die Startseite" not in " ".join(gruende):
            gruende.append("auf der Seite kommt kein Stichwort aus dem Titel vor (" + ", ".join(sw[:4]) + ")")
        treffer = {m.group(0).lower() for m in TICKET.finditer(inhalt(html))}
        if len(treffer) >= 2 or re.search(r"ticket|shop|checkout|cart|kasse|billet", ziel, re.I) and treffer:
            gruende.append("sieht aus wie eine Ticket- oder Shopseite")
    return gruende


def haeuser_aktualisieren(items: list[dict]) -> dict:
    """data/haeuser.json pflegen: pro Haus (ort|stadt) die Übersichtsseite der Ausstellungen.
    Bestehende Einträge (auch von Hand oder von der Claude-Recherche korrigierte) bleiben erhalten."""
    haeuser = lade_json(HAEUSER, {})
    for x in items:
        q = x.get("quelle")
        if not q or not q.startswith("http"):
            continue
        k = f"{x['ort']}|{x['stadt']}"
        if k not in haeuser:
            haeuser[k] = {"uebersicht": uebersicht_aus(q), "automatisch": True}
    # Website (Domain) des Hauses: häufigste Domain seiner Links, Fremdportale ausgenommen.
    # Von Hand oder von der Recherche gesetzte Werte (ohne "website_automatisch") bleiben unverändert.
    hosts: dict[str, list[str]] = defaultdict(list)
    for x in items:
        q = str(x.get("quelle") or "")
        if q.startswith("http") and not fremdportal(host(q)):
            hosts[f"{x['ort']}|{x['stadt']}"].append(host(q))
    for k, h in haeuser.items():
        if h.get("website") and not h.get("website_automatisch"):
            continue
        kand = hosts.get(k) or ([host(h["uebersicht"])] if not fremdportal(host(h["uebersicht"])) else [])
        if kand:
            h["website"] = max(set(kand), key=kand.count)
            h["website_automatisch"] = True
    schreibe_json(HAEUSER, haeuser)
    return haeuser


# ---------------------------------------------------------------- Abrufen
_robots: dict[str, robotparser.RobotFileParser | None] = {}
_session = requests.Session()
_session.headers.update({"User-Agent": UA, "Accept-Language": "de,en;q=0.8"})


def darf(url: str) -> bool:
    u = urlparse(url)
    basis = f"{u.scheme}://{u.netloc}"
    if basis not in _robots:
        rp = robotparser.RobotFileParser()
        try:
            r = _session.get(basis + "/robots.txt", timeout=TIMEOUT)
            if r.status_code >= 400:
                rp = None                       # keine robots.txt: alles erlaubt
            else:
                rp.parse(r.text.splitlines())
        except Exception:
            rp = None
        _robots[basis] = rp
    rp = _robots[basis]
    return True if rp is None else rp.can_fetch(UA, url)


def abrufen(url: str) -> dict:
    if not darf(url):
        return {"status": "robots", "text": "", "html": ""}
    try:
        r = _session.get(url, timeout=TIMEOUT, allow_redirects=True)
        ct = r.headers.get("content-type", "")
        if "charset" not in ct.lower():
            r.encoding = r.apparent_encoding or "utf-8"
        html = r.text if ("html" in ct or not ct) and len(r.content) < 6_000_000 else ""
        return {"status": r.status_code, "html": html, "final": r.url}
    except requests.exceptions.SSLError:
        return {"status": "ssl", "html": ""}
    except requests.exceptions.ConnectionError:
        return {"status": "verbindung", "html": ""}
    except requests.exceptions.Timeout:
        return {"status": "zeitueberschreitung", "html": ""}
    except Exception as e:  # noqa: BLE001
        return {"status": f"fehler: {type(e).__name__}", "html": ""}


def nach_host_abrufen(urls: list[str]) -> dict[str, dict]:
    """Pro Server nacheinander mit Pause, verschiedene Server parallel."""
    nach_host: dict[str, list[str]] = defaultdict(list)
    for u in urls:
        nach_host[urlparse(u).netloc].append(u)
    ergebnis: dict[str, dict] = {}

    def arbeite(liste):
        for i, u in enumerate(liste):
            if i:
                time.sleep(PAUSE_PRO_HOST)
            ergebnis[u] = abrufen(u)

    with ThreadPoolExecutor(max_workers=12) as ex:
        list(ex.map(arbeite, nach_host.values()))
    return ergebnis


# ---------------------------------------------------------------- Auswerten
WECHSELND = re.compile(
    r"\b\d{1,2}[:.]\d{2}\s*(uhr|h)?\b"                 # Uhrzeiten
    r"|\bheute\b.*?(geöffnet|geschlossen)"             # „heute geöffnet“
    r"|\b(cookie|newsletter|warenkorb|instagram|facebook)\b[^.]{0,80}", re.I)


def inhalt(html: str) -> str:
    """Sichtbaren Haupttext einer Seite gewinnen und Wechselndes (Uhrzeiten, Cookie-Hinweise) entfernen."""
    soup = BeautifulSoup(html, "html.parser")
    for t in soup(["script", "style", "noscript", "svg", "iframe", "form", "header", "footer", "nav"]):
        t.decompose()
    haupt = soup.find("main") or soup.find(attrs={"role": "main"}) or soup.body or soup
    text = " ".join(haupt.get_text(" ").split())
    return WECHSELND.sub(" ", text)


def kurz_hash(s: str) -> str:
    return hashlib.sha1(s.encode("utf-8")).hexdigest()[:16]


def neue_zeilen(alt: str, neu: str, n: int = 6) -> list[str]:
    """Ein paar Textstücke, die neu hinzugekommen sind, als Hinweis für die Recherche."""
    alt_s = set(re.split(r"(?<=[^\d\s][.!?])\s+|\s{2,}", alt))
    stuecke = [s.strip() for s in re.split(r"(?<=[^\d\s][.!?])\s+|\s{2,}", neu) if 25 <= len(s.strip()) <= 220]
    return [s for s in stuecke if s not in alt_s][:n]


def iso_datum(s) -> str | None:
    if not s:
        return None
    m = re.match(r"(\d{4}-\d{2}-\d{2})", str(s))
    return m.group(1) if m else None


def jsonld_events(html: str, basis: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    gefunden = []

    def durchsuche(o):
        if isinstance(o, list):
            for e in o:
                durchsuche(e)
        elif isinstance(o, dict):
            typ = o.get("@type")
            typen = typ if isinstance(typ, list) else [typ]
            if any(t in ("ExhibitionEvent", "Event", "VisualArtsEvent") for t in typen if isinstance(t, str)):
                ort = o.get("location")
                if isinstance(ort, list):
                    ort = ort[0] if ort else None
                ortname = ort.get("name") if isinstance(ort, dict) else (ort if isinstance(ort, str) else None)
                adr = ort.get("address") if isinstance(ort, dict) else None
                if isinstance(adr, dict):
                    adr = ", ".join(str(adr.get(k)) for k in ("streetAddress", "postalCode", "addressLocality") if adr.get(k))
                gefunden.append({
                    "titel": htmlmod.unescape(" ".join(str(o.get("name", "")).split()))[:200],
                    "start": iso_datum(o.get("startDate")),
                    "ende": iso_datum(o.get("endDate")),
                    "ort": ortname, "adresse": adr if isinstance(adr, str) else None,
                    "url": urljoin(basis, o["url"]) if isinstance(o.get("url"), str) else basis,
                    "typ": "/".join(t for t in typen if isinstance(t, str)),
                })
            for v in o.values():
                if isinstance(v, (list, dict)):
                    durchsuche(v)

    for s in soup.find_all("script", type=lambda t: t and "ld+json" in t):
        try:
            durchsuche(json.loads(s.string or s.get_text() or "null"))
        except Exception:
            continue
    return gefunden


def ics_links(html: str, basis: str) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    links = set()
    for a in soup.find_all(["a", "link"], href=True):
        h = a["href"]
        if a.get("type") == "text/calendar" or re.search(r"\.ics(\?|$)", h) or h.startswith("webcal:"):
            links.add(urljoin(basis, h.replace("webcal://", "https://")))
    return sorted(links)[:5]


def ics_events(url: str) -> list[dict]:
    try:
        from icalendar import Calendar
        if not darf(url):
            return []
        r = _session.get(url, timeout=TIMEOUT)
        if r.status_code >= 400 or len(r.content) > 3_000_000:
            return []
        cal = Calendar.from_ical(r.content)
    except Exception:
        return []
    out = []
    for ev in cal.walk("VEVENT"):
        try:
            s, e = ev.get("dtstart"), ev.get("dtend")
            s = s.dt if s else None
            e = e.dt if e else None
            s = s.date() if isinstance(s, datetime) else s
            e = e.date() if isinstance(e, datetime) else e
            # Nur mehrtägige Termine sind vermutlich Ausstellungen (keine Führungen o. ä.)
            if not s or not e or (e - s).days < 7 or e < HEUTE:
                continue
            out.append({"titel": str(ev.get("summary", ""))[:200], "start": s.isoformat(),
                        "ende": (e - timedelta(days=1)).isoformat(), "ort": str(ev.get("location", "") or "") or None,
                        "adresse": None, "url": str(ev.get("url", "") or url), "typ": "ics"})
        except Exception:
            continue
    return out


def plausibel(v: dict) -> bool:
    """Nur Termine, die nach Ausstellung aussehen: mindestens 7 Tage Laufzeit, höchstens 3 Jahre
    (sonst Dauerausstellung), nicht vorbei, und keine typischen Veranstaltungswörter im Titel."""
    try:
        s = date.fromisoformat(v["start"]) if v.get("start") else None
        e = date.fromisoformat(v["ende"]) if v.get("ende") else None
    except ValueError:
        return False
    if not s or not e or e < HEUTE:
        return False
    dauer = (e - s).days
    if dauer < 7 or dauer > 3 * 365:
        return False
    if re.search(r"führung|fuhrung|workshop|markt|konzert|lesung|vortrag|kinder|familien|baustelle|"
                 r"tour\b|talk|kurs|atelier für|ferien|dauerausstellung|permanent", v["titel"], re.I):
        return False
    return True


def schon_bekannt(v: dict, items: list[dict]) -> bool:
    t = norm(v["titel"])
    if not t:
        return True
    for x in items:
        xt = norm(x["titel"])
        if t == xt or (len(t) > 12 and (t in xt or xt in t)):
            return True
    return False


# ---------------------------------------------------------------- Hauptprogramm
def main() -> int:
    items = json.loads(DATA.read_text(encoding="utf-8"))
    laufend = [x for x in items if aktuell(x)]
    haeuser = haeuser_aktualisieren(items)
    zustand = lade_json(ZUSTAND, {"seiten": {}, "links": {}})
    zustand.setdefault("seiten", {})
    zustand.setdefault("links", {})

    # Welche Häuser sind aktuell relevant? Alle mit laufender/kommender Ausstellung,
    # dazu Häuser mit beendeten Ausstellungen der letzten 12 Monate (dort kommen oft neue).
    grenze = (HEUTE - timedelta(days=365)).isoformat()
    relevante = {f"{x['ort']}|{x['stadt']}" for x in items if aktuell(x) or (x.get("ende") or "") >= grenze}
    seiten = {}
    for k in sorted(relevante):
        h = haeuser.get(k)
        if h and h.get("uebersicht"):
            seiten[h["uebersicht"]] = k
    links = sorted({x["quelle"] for x in laufend if str(x.get("quelle", "")).startswith("http")})
    alle_urls = list(dict.fromkeys(list(seiten) + links))[:MAX_SEITEN]

    print(f"Rufe {len(alle_urls)} Seiten ab ({len(seiten)} Übersichten, {len(links)} Links) …", flush=True)
    res = nach_host_abrufen(alle_urls)
    heute = HEUTE.isoformat()

    # 1. Änderungswächter
    for url, haus in seiten.items():
        r = res.get(url, {})
        alt = zustand["seiten"].get(url, {})
        eintrag = {**alt, "haus": haus, "zuletzt_abgerufen": heute, "status": r.get("status")}
        if r.get("status") == 200 and r.get("html"):
            text = inhalt(r["html"])
            h = kurz_hash(text)
            if alt.get("hash") and alt["hash"] != h:
                eintrag["geaendert_am"] = heute
                eintrag["neu_im_text"] = neue_zeilen(alt.get("text", ""), text)
            eintrag["hash"] = h
            eintrag["text"] = text[:20000]          # für den Vergleich beim nächsten Mal
            eintrag.setdefault("erstmals", heute)
        zustand["seiten"][url] = eintrag

    # 2. Link-Prüfer
    for url in links:
        r = res.get(url, {})
        alt = zustand["links"].get(url, {})
        st = r.get("status")
        # 401/403/429: Server sperrt Bots, Seite existiert aber vermutlich; zählt nicht als tot
        ok = (isinstance(st, int) and (st < 400 or st in (401, 403, 405, 429))) or st == "robots"
        fehl = 0 if ok else alt.get("fehlschlaege", 0) + 1
        zustand["links"][url] = {"status": st, "fehlschlaege": fehl, "zuletzt": heute,
                                 **({"weiterleitung": r["final"]} if r.get("final") and r["final"].rstrip("/") != url.rstrip("/") else {})}
    # Plausibilität: führt ein funktionierender Link wirklich zur Ausstellungsseite des Museums?
    verdacht = []
    for x in laufend:
        url = str(x.get("quelle") or "")
        r = res.get(url, {})
        if not url.startswith("http") or r.get("status") != 200:
            continue
        g = link_verdacht(x, url, r, haeuser)
        if g:
            verdacht.append({"titel": x["titel"], "haus": f"{x['ort']}|{x['stadt']}", "url": url, "gruende": g})
    verdacht.sort(key=lambda e: (e["haus"], e["titel"]))
    # nicht mehr verwendete Links vergessen
    zustand["links"] = {u: v for u, v in zustand["links"].items() if u in set(links)}

    # 3. Strukturierte Daten und Kalender-Feeds
    vorschlaege, feeds = [], {}
    for url in alle_urls:
        r = res.get(url, {})
        if r.get("status") != 200 or not r.get("html"):
            continue
        for v in jsonld_events(r["html"], r.get("final") or url):
            if (v.get("ende") or "9999") >= heute:
                v["gefunden_auf"] = url
                v["haus"] = seiten.get(url)
                vorschlaege.append(v)
        for f in ics_links(r["html"], r.get("final") or url):
            feeds[f] = seiten.get(url) or url
    for f, haus in list(feeds.items())[:40]:
        for v in ics_events(f):
            v["gefunden_auf"] = f
            v["haus"] = haus if "|" in str(haus) else None
            vorschlaege.append(v)
    eindeutig, gesehen = [], set()
    for v in vorschlaege:
        k = (norm(v["titel"]), v.get("start"))
        if k in gesehen or not plausibel(v) or schon_bekannt(v, items):
            continue
        gesehen.add(k)
        eindeutig.append(v)

    schreibe_json(ZUSTAND, zustand)

    # ------------------------------------------------------------ Bericht
    seit = (HEUTE - timedelta(days=FENSTER_TAGE)).isoformat()
    geaendert = sorted(
        [{"haus": v.get("haus"), "url": u, "geaendert_am": v["geaendert_am"], "neu_im_text": v.get("neu_im_text", [])}
         for u, v in zustand["seiten"].items() if v.get("geaendert_am", "") >= seit],
        key=lambda e: e["geaendert_am"], reverse=True)
    tot = sorted([{"url": u, "status": v["status"], "fehlschlaege": v["fehlschlaege"],
                   "ausstellungen": [x["titel"] for x in laufend if x.get("quelle") == u]}
                  for u, v in zustand["links"].items() if v["fehlschlaege"] >= TOT_NACH], key=lambda e: e["url"])
    def gleich(a: str, b: str) -> bool:
        pa, pb = urlparse(a), urlparse(b)
        ha, hb = pa.netloc.lower().removeprefix("www."), pb.netloc.lower().removeprefix("www.")
        wa = re.sub(r"^/(de|en|fr|it|nl|es)(?=/|$)", "", pa.path.rstrip("/"))
        wb = re.sub(r"^/(de|en|fr|it|nl|es)(?=/|$)", "", pb.path.rstrip("/"))
        return ha == hb and (wa == wb or (not wa and not pa.query))
    umgeleitet = sorted([{"url": u, "neu": v["weiterleitung"]} for u, v in zustand["links"].items()
                         if v.get("weiterleitung") and v["fehlschlaege"] == 0 and not gleich(u, v["weiterleitung"])],
                        key=lambda e: e["url"])
    unerreichbar = sorted([{"haus": v.get("haus"), "url": u, "status": v.get("status")}
                           for u, v in zustand["seiten"].items() if v.get("status") not in (200, "robots", 401, 403, 429) and v.get("zuletzt_abgerufen") == heute],
                          key=lambda e: str(e["haus"]))
    bericht = {"stand": heute, "geaendert": geaendert, "tote_links": tot, "weiterleitungen": umgeleitet,
               "links_pruefen": verdacht,
               "vorschlaege": eindeutig, "uebersicht_unerreichbar": unerreichbar,
               "zahlen": {"uebersichten": len(seiten), "links": len(links), "feeds": len(feeds)}}
    schreibe_json(BERICHT_JSON, bericht)

    z = [f"BERICHT DES ÄNDERUNGSWÄCHTERS, Stand {heute}",
         f"Geprüft: {len(seiten)} Ausstellungsübersichten, {len(links)} Links, {len(feeds)} Kalender-Feeds.", ""]
    z.append(f"1. GEÄNDERTE AUSSTELLUNGSSEITEN (letzte {FENSTER_TAGE} Tage): {len(geaendert)}")
    for e in geaendert:
        z.append(f"   - {e['haus']} | {e['url']} | geändert am {e['geaendert_am']}")
        for s in e["neu_im_text"][:4]:
            z.append(f"       neu: {s}")
    z += ["", f"2. TOTE LINKS (mindestens {TOT_NACH} Fehlschläge in Folge): {len(tot)}"]
    for e in tot:
        z.append(f"   - {e['url']} (Status {e['status']}) bei: {'; '.join(e['ausstellungen'])}")
    z += ["", f"   Weiterleitungen (Link funktioniert, zeigt aber woandershin): {len(umgeleitet)}"]
    for e in umgeleitet[:60]:
        z.append(f"   - {e['url']} -> {e['neu']}")
    z += ["", f"   Links prüfen (funktionieren, führen aber vermutlich nicht zur Ausstellungsseite des Museums): {len(verdacht)}"]
    for e in verdacht:
        z.append(f"   - {e['titel']} | {e['haus']} | {e['url']}")
        for g in e["gruende"]:
            z.append(f"       Grund: {g}")
    z += ["", f"3. VORSCHLÄGE AUS STRUKTURIERTEN DATEN UND KALENDER-FEEDS (noch nicht im Kalender): {len(eindeutig)}"]
    for v in eindeutig[:150]:
        z.append(f"   - {v['titel']} | {v.get('start') or '?'} bis {v.get('ende') or '?'} | Haus: {v.get('haus') or v.get('ort') or '?'}"
                 f"{' | Adresse: ' + v['adresse'] if v.get('adresse') else ''} | {v.get('url')}")
    z += ["", f"4. ÜBERSICHTSSEITEN HEUTE NICHT ERREICHBAR (eventuell Adresse in data/haeuser.json korrigieren): {len(unerreichbar)}"]
    for e in unerreichbar[:80]:
        z.append(f"   - {e['haus']} | {e['url']} | Status {e['status']}")
    BERICHT_TXT.write_text("\n".join(z) + "\n", encoding="utf-8")
    print("\n".join(z[:3]))
    print(f"Geändert: {len(geaendert)} · tote Links: {len(tot)} · Links prüfen: {len(verdacht)} · Vorschläge: {len(eindeutig)} · unerreichbar: {len(unerreichbar)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
