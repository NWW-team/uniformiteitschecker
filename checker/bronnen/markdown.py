"""Pagina's uitlezen uit de markdown-weergave van nederlandwereldwijd.nl.

De site geeft op dezelfde URL markdown terug als de client `Accept: text/markdown`
meestuurt: YAML-metadata bovenaan, daaronder de pagina met koppen als `#`, lijsten als
`-` en links als `[tekst](url)`. Dat is veel kleiner dan de HTML en laat geen
uitklap-opmaak achter, dus we gebruiken het waar de opmaak er niet toe doet. Wat
markdown niet laat zien (is een tekstblok een callout of een gewone alinea, is een
`###` een uitklapper) lezen we dus ook niet; daarvoor blijft de HTML-extractie.

Het resultaat is een gewone `Pagina`: de koppen en secties hebben dezelfde vorm als bij
de HTML-extractie, zodat de bestaande detectoren ze ook lezen.
"""

from __future__ import annotations

import re
from typing import Any

import yaml

from ..model import Pagina, Sectie

_KOP = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_LINK = re.compile(r"(?<!!)\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")


def splits_metadata(markdown: str) -> tuple[dict[str, Any], str]:
    """Scheid de YAML-kop van de pagina. Zonder kop: lege metadata."""
    if not markdown.startswith("---\n"):
        return {}, markdown
    einde = markdown.find("\n---\n", 4)
    if einde == -1:
        return {}, markdown
    try:
        metadata = yaml.safe_load(markdown[4:einde]) or {}
    except yaml.YAMLError:
        metadata = {}
    return (metadata if isinstance(metadata, dict) else {}), markdown[einde + 5 :].lstrip("\n")


def platte_tekst(markdown: str) -> str:
    """Markdown zonder opmaak: links worden hun tekst, nadruk en lijstmarkeringen vallen weg."""
    tekst = _LINK.sub(lambda m: m.group(1), markdown)
    tekst = re.sub(r"[*_`]{1,3}", "", tekst)
    tekst = re.sub(r"^\s*(?:[-*+]|\d+\.)\s+", "", tekst, flags=re.M)
    return tekst


def koppen(body: str) -> list[dict[str, object]]:
    """Alle koppen op volgorde, in dezelfde vorm als `extraheer_koppen` voor HTML."""
    uit = []
    in_code = False
    for regel in body.splitlines():
        if regel.startswith("```"):
            in_code = not in_code
        m = None if in_code else _KOP.match(regel)
        if m:
            uit.append({"niveau": len(m.group(1)), "tekst": platte_tekst(m.group(2)).strip()})
    return uit


def blokken(body: str) -> list[tuple[str, str]]:
    """De pagina als reeks blokken: ("kop2", titel), ("tekst", alinea), ...

    Een blok is een kop of een alinea (of lijst) tussen lege regels. De volgorde is wat
    ertoe doet: "staat direct onder de intro" is een uitspraak over deze reeks.
    """
    uit: list[tuple[str, str]] = []
    huidig: list[str] = []

    def sluit() -> None:
        if huidig:
            uit.append(("tekst", "\n".join(huidig).strip()))
            huidig.clear()

    for regel in body.splitlines():
        m = _KOP.match(regel)
        if m:
            sluit()
            uit.append((f"kop{len(m.group(1))}", platte_tekst(m.group(2)).strip()))
        elif not regel.strip():
            sluit()
        else:
            huidig.append(regel.rstrip())
    sluit()
    return uit


def links(body: str) -> list[dict[str, Any]]:
    """Elke link met de h2 waaronder hij staat ("" voor de intro)."""
    uit = []
    sectie = ""
    for regel in body.splitlines():
        m = _KOP.match(regel)
        if m and len(m.group(1)) == 2:
            sectie = platte_tekst(m.group(2)).strip()
        for tekst, url in _LINK.findall(regel):
            uit.append({"tekst": tekst.strip(), "url": url, "sectie": sectie, "status": None})
    return uit


def secties(body: str) -> list[Sectie]:
    """Secties zoals `extraheer_secties`: een h2 is een stap, een h3 een uitklapper."""
    uit: list[Sectie] = []
    stap = ""
    huidig: Sectie | None = None

    def nieuw(sectie: Sectie) -> None:
        nonlocal huidig
        uit.append(sectie)
        huidig = sectie

    for soort, tekst in blokken(body):
        if soort == "kop2":
            stap = tekst
            nieuw(Sectie(stap=stap))
        elif soort == "kop3":
            nieuw(Sectie(stap=stap, titel=tekst, niveau=3))
        elif soort in ("kop4", "kop5", "kop6"):
            if huidig is not None:
                huidig.koppen.append({"niveau": int(soort[3]), "tekst": tekst})
        elif soort == "tekst" and huidig is not None:
            plat = platte_tekst(tekst)
            huidig.tekst = (huidig.tekst + "\n" + plat).strip() if huidig.tekst else plat
    return uit


def lees_markdown_pagina(
    markdown: str,
    url: str,
    *,
    familie: str,
    familie_sleutel: str,
    bron_id: str = "nww-nl",
    taal: str = "nl",
    opgehaald_op: str = "",
) -> Pagina:
    """Zet de markdown van één pagina om in het `Pagina`-contract."""
    metadata, body = splits_metadata(markdown)
    kop_lijst = koppen(body)
    titel = next((str(k["tekst"]) for k in kop_lijst if k["niveau"] == 1), str(metadata.get("title", "")))
    # Alleen de metadata die detectie of rapport gebruikt; de rest (breadcrumbs,
    # taalversies) maakt de snapshot onnodig groot.
    bewaard = {
        k: metadata[k]
        for k in ("title", "last_updated", "published", "countries", "content_owner")
        if k in metadata
    }
    return Pagina(
        url=url,
        bron_id=bron_id,
        taal=taal,
        familie=familie,
        familie_sleutel=familie_sleutel,
        titel=titel,
        opgehaald_op=opgehaald_op,
        koppen=kop_lijst,
        # `tekst` blijft leeg: de markdown staat al in de snapshot en is er het bronmateriaal van.
        secties=secties(body),
        metadata=bewaard,
        markdown=body,
        links=links(body),
    )
