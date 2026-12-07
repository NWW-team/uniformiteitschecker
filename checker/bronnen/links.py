"""Links van uitgelezen pagina's controleren.

Interne links (naar nederlandwereldwijd.nl of netherlandsworldwide.nl) controleren we
tegen de sitemap: staat het pad erin, dan bestaat de pagina, en dat kost geen verzoek.
Staat het er niet in, dan vragen we de pagina zelf op. Externe links krijgen een HEAD
en, als de site dat weigert, een GET. Elke URL gaat één keer langs, ook als hij op
tientallen pagina's staat, en het resultaat blijft in `.cache/links.json`.

`status` is een HTTP-code (200 = in orde) of een korte omschrijving van wat er misging
("time-out", "dns"). Detectie beslist later wat een fout is; een 403 of 429 van een
buitenlandse overheidssite is vaak een blokkade voor robots en geen kapotte link.
"""

from __future__ import annotations

import json
import pathlib
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Iterable

from ..model import Pagina
from .ophalen import USER_AGENT

CACHE_PAD = pathlib.Path(".cache/links.json")
EIGEN_HOSTS = {
    "www.nederlandwereldwijd.nl",
    "nederlandwereldwijd.nl",
    "www.netherlandsworldwide.nl",
    "netherlandsworldwide.nl",
}
# Geen webadres dat we kunnen controleren.
OVERSLAAN = ("mailto:", "tel:", "#", "javascript:")
# De omgeving (bijvoorbeeld een sandbox met een netwerkproxy) laat deze host niet toe. Dat
# zegt niets over de link zelf, dus het wordt niet onthouden en niet als fout gemeld.
GEBLOKKEERD = "Tunnel connection failed"
PAUZE_EIGEN = 1.0
PAUZE_EXTERN = 0.3


def absoluut(url: str, basis: str) -> str:
    return urllib.parse.urljoin(basis, url).split("#", 1)[0]


def _pad(url: str) -> str:
    return urllib.parse.urlsplit(url).path.rstrip("/") or "/"


def _vraag(url: str, methode: str) -> int | str:
    verzoek = urllib.request.Request(url, method=methode, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(verzoek, timeout=20) as antwoord:
            return antwoord.status
    except urllib.error.HTTPError as fout:
        return fout.code
    except urllib.error.URLError as fout:
        reden = fout.reason
        if isinstance(reden, socket.gaierror):
            return "dns"
        if isinstance(reden, (socket.timeout, TimeoutError)):
            return "time-out"
        return f"fout: {str(reden)[:60]}"
    except (socket.timeout, TimeoutError):
        return "time-out"
    except Exception as fout:  # ongeldige URL, afgebroken verbinding
        return f"fout: {str(fout)[:60]}"


def controleer_url(url: str) -> int | str:
    status = _vraag(url, "HEAD")
    # Veel servers kennen HEAD niet of weigeren het; een GET geeft het eerlijke antwoord.
    if isinstance(status, str) or status in (400, 403, 404, 405, 406, 429, 501):
        tweede = _vraag(url, "GET")
        if not (isinstance(tweede, str) and not isinstance(status, str)):
            status = tweede
    return status


def _omgeving_bereikt_internet() -> bool:
    """Kan deze omgeving een bekende, altijd bereikbare site bereiken?

    Zonder deze proef betekent "dns" niets: in een omgeving zonder uitgaand verkeer geeft
    elke onbekende host die fout, en dan zou elke externe link als kapot gemeld worden.
    """
    return controleer_url("http://example.com") == 200


def controleer_links(
    paginas: Iterable[Pagina],
    sitemap_urls: Iterable[str],
    *,
    cache_pad: pathlib.Path = CACHE_PAD,
    pauze: bool = True,
) -> None:
    """Vul `status` bij elke link."""
    paginas = list(paginas)
    bekend_pad = {_pad(u) for u in sitemap_urls}
    cache: dict[str, int | str] = {}
    geblokkeerd: set[str] = set()
    internet: bool | None = None  # pas bepalen als er een dns-fout is
    if cache_pad.exists():
        cache = json.loads(cache_pad.read_text(encoding="utf-8"))

    gedaan = 0
    for pagina in paginas:
        for link in pagina.links:
            if link["url"].startswith(OVERSLAAN):
                link["status"] = None
                continue
            url = absoluut(link["url"], pagina.url)
            if not url.startswith(("http://", "https://")):
                link["status"] = None
                continue
            host = urllib.parse.urlsplit(url).hostname or ""
            if host in EIGEN_HOSTS and _pad(url) in bekend_pad:
                link["status"] = 200
                continue
            if host in geblokkeerd:
                link["status"] = None
                continue
            if url not in cache:
                status = controleer_url(url)
                if status == "dns":
                    if internet is None:
                        internet = _omgeving_bereikt_internet()
                    if not internet:
                        geblokkeerd.add(host)
                        link["status"] = None
                        continue
                if isinstance(status, str) and GEBLOKKEERD in status:
                    geblokkeerd.add(host)
                    link["status"] = None
                    continue
                cache[url] = status
                gedaan += 1
                if pauze:
                    time.sleep(PAUZE_EIGEN if host in EIGEN_HOSTS else PAUZE_EXTERN)
                if gedaan % 25 == 0:
                    cache_pad.parent.mkdir(parents=True, exist_ok=True)
                    cache_pad.write_text(json.dumps(cache, indent=1), encoding="utf-8")
            link["status"] = cache[url]

    cache_pad.parent.mkdir(parents=True, exist_ok=True)
    cache_pad.write_text(json.dumps(cache, indent=1, sort_keys=True), encoding="utf-8")
    print(f"  links: {gedaan} nieuw gecontroleerd, {len(cache) - gedaan} uit de cache", file=sys.stderr)
    if geblokkeerd:
        print(f"  links: niet te bereiken vanuit deze omgeving, dus niet gecontroleerd: {', '.join(sorted(geblokkeerd))}", file=sys.stderr)
