"""Landenpagina's over het legaliseren van buitenlandse documenten.

Anders dan bij de paspoort-landenpagina's is de opbouw hier een afspraak en geen
statistiek: elke pagina begint met een intro, dan de Let op-zin, dan Goed om te weten, de
stappen, Heeft u het document nog niet?, en sluit af met Na legalisatie, Contact en Meer
over legaliseren. Wat bewust anders is (omgekeerde volgorde, de ambassadestap, pagina's
waar niets te legaliseren valt) staat in `regels/legaliseren.yaml`; alles daarbuiten is
een signaal.

Zes detectoren, allemaal op de markdown van de pagina:

    legaliseren_letop      de Let op-zin onder de intro: tekst, landnaam, link, plek
    legaliseren_opbouw     vaste blokken, volgorde, stapnummering, kopniveaus, standaardtekst
    legaliseren_meer       de links onder Meer over legaliseren, per land
    legaliseren_ambassade  de stap met legalisatie door de Nederlandse ambassade
    legaliseren_links      links die niet werken
    legaliseren_tekst      spatiefouten en tikfouten
"""

from __future__ import annotations

import functools
import pathlib
import re
import unicodedata
import urllib.parse
from collections import Counter, defaultdict
from typing import Iterable

import yaml

from ..bronnen.markdown import blokken, platte_tekst
from ..model import (
    SOORT_INHOUDELIJK,
    SOORT_SCHRIJFRICHTLIJN,
    SOORT_STRUCTUUR,
    Bevinding,
    Pagina,
    bepaal_eigenaar,
)
from .stappenplan import _afkappen

REGEL_LETOP = "legaliseren_letop"
REGEL_OPBOUW = "legaliseren_opbouw"
REGEL_MEER = "legaliseren_meer"
REGEL_AMBASSADE = "legaliseren_ambassade"
REGEL_LINKS = "legaliseren_links"
REGEL_TEKST = "legaliseren_tekst"

CAT_LETOP = "Let op-tekst onder de intro"
CAT_OPBOUW = "Opbouw van de pagina"
CAT_KOPPEN = "Koppenstructuur"
CAT_STANDAARD = "Afwijkingen van standaardteksten"
CAT_MEER = "Links onder Meer over legaliseren"
CAT_AMBASSADE = "Legalisatie door de Nederlandse ambassade"
CAT_LINKS = "Links die niet werken"
CAT_TEKST = "Spelling en typografie"

REGELS_PAD = pathlib.Path("regels/legaliseren.yaml")
AANTAL_BEWIJS = 3
MIN_ZUSTERS = 5
MIN_EENSGEZIND = 0.8

_H1 = re.compile(r"^Legaliseren van documenten (?:uit|van) (?P<land>.+) voor gebruik in Nederland$")
_LETOP = re.compile(
    r"^Wilt u een Nederlands document gebruiken (?P<vz>in|op) (?P<land>.+?)\? Kijk dan op de pagina (?P<rest>.+?)\.?$",
    re.S,
)
_LINK = re.compile(r"\[([^\]]*)\]\(([^)\s]+)\)")


@functools.lru_cache(maxsize=1)
def regels(pad: pathlib.Path = REGELS_PAD) -> dict:
    return yaml.safe_load(pad.read_text(encoding="utf-8"))


# --- hulpfuncties ----------------------------------------------------------------


def _norm(tekst: str) -> str:
    """Titel zonder "Stap 3:", spaties en hoofdletters: de sleutel om koppen te vergelijken."""
    tekst = re.sub(r"^stap\s*\d+\s*[:.\-–]?\s*", "", tekst.strip(), flags=re.I)
    return " ".join(tekst.casefold().split())


def _zonder_accent(tekst: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", tekst) if not unicodedata.combining(c))


def _pad(url: str) -> str:
    """Het pad van een link, zonder domein, slash of anker."""
    return (urllib.parse.urlsplit(url).path.rstrip("/") or "/").casefold()


def _land_uit_kop(pagina: Pagina) -> str:
    m = _H1.match(pagina.titel)
    return m.group("land") if m else pagina.familie_sleutel


def _h2_koppen(pagina: Pagina) -> list[str]:
    return [str(k["tekst"]) for k in pagina.koppen if k["niveau"] == 2]


def _deel_voor_h2(pagina: Pagina) -> list[tuple[str, str]]:
    """De blokken tussen de h1 en de eerste h2: de intro en wat daaronder staat."""
    uit = []
    for soort, tekst in blokken(pagina.markdown):
        if soort == "kop2":
            break
        if soort == "tekst":
            uit.append((soort, tekst))
    return uit


def _blok_tekst(pagina: Pagina, h2_sleutel: str, h3_sleutel: str | None = None) -> str | None:
    """De platte tekst onder een h2 (of een h3 daarin), of None als hij ontbreekt."""
    in_h2 = False
    in_h3 = h3_sleutel is None
    delen: list[str] = []
    for soort, tekst in blokken(pagina.markdown):
        if soort == "kop2":
            if in_h2:
                break
            in_h2 = _norm(tekst) == h2_sleutel
            continue
        if not in_h2:
            continue
        if soort == "kop3":
            if h3_sleutel is not None:
                if in_h3 and delen is not None and any(delen):
                    break
                in_h3 = _norm(tekst) == h3_sleutel
            continue
        if in_h3 and soort == "tekst":
            delen.append(platte_tekst(tekst))
    return "\n".join(delen).strip() if (in_h2 and (delen or h3_sleutel is None)) else None


def _meld(
    *,
    regel_id: str,
    soort: str,
    categorie: str,
    titel: str,
    sleutel: str,
    afwijkend: list[tuple[Pagina, str]],
    n: int,
    toelichting: str,
    actie: str,
    zusters: list[tuple[Pagina, str]] | None = None,
    elders: str = "",
    zekerheid: str | None = None,
) -> Bevinding:
    """Eén bevinding met alle pagina's erin die dezelfde afwijking hebben."""
    afwijkend = sorted(afwijkend, key=lambda v: v[0].url)
    zusters = zusters or []
    return Bevinding(
        regel_id=regel_id,
        soort=soort,
        eigenaar=bepaal_eigenaar(soort),
        categorie=categorie,
        titel=titel,
        urls=[p.url for p, _ in afwijkend],
        # Zonder de afwijkende landen, zodat de vingerafdruk gelijk blijft als er één is verbeterd.
        locatie={"familie": afwijkend[0][0].familie, "sleutel": sleutel},
        waargenomen=" | ".join(f"{p.familie_sleutel}: {w}" for p, w in afwijkend),
        elders=elders,
        zusters=[
            {"url": p.url, "variant": p.familie_sleutel, "waarde": w}
            for p, w in sorted(zusters, key=lambda v: v[0].url)[:AANTAL_BEWIJS]
        ],
        telling={"n": n, "eens": max(n - len(afwijkend), 0), "afwijkend": len(afwijkend)},
        voorgestelde_actie=actie,
        zekerheid=zekerheid or ("hoog" if len(afwijkend) == 1 else "middel"),
        toelichting=toelichting,
    )


def _groepeer(
    regel_id: str,
    categorie: str,
    soort: str,
    gevonden: dict[str, dict],
    n: int,
) -> list[Bevinding]:
    """Zet {sleutel: {titel, toelichting, actie, paginas: [(p, w)], ...}} om in bevindingen."""
    return [
        _meld(
            regel_id=regel_id,
            soort=g.get("soort", soort),
            categorie=categorie,
            titel=g["titel"],
            sleutel=sleutel,
            afwijkend=g["paginas"],
            n=n,
            toelichting=g["toelichting"],
            actie=g["actie"],
            zusters=g.get("zusters"),
            zekerheid=g.get("zekerheid"),
        )
        for sleutel, g in sorted(gevonden.items())
    ]


def _voeg_toe(gevonden: dict, sleutel: str, pagina: Pagina, waarde: str, **kenmerken) -> None:
    g = gevonden.setdefault(sleutel, {"paginas": [], **kenmerken})
    g["paginas"].append((pagina, waarde))


def _opzet(pagina: Pagina) -> bool:
    """Heeft deze pagina de gewone opzet? Anders is hij bewust uitgezonderd."""
    return pagina.familie_sleutel not in regels()["afwijkende_opzet"]


# --- 1. Let op-tekst ---------------------------------------------------------------


def detecteer_letop(paginas: Iterable[Pagina], **_: object) -> list[Bevinding]:
    """De zin onder de intro: aanwezig, op de juiste plek, goede tekst, goede link."""
    r = regels()["letop"]
    alle = list(paginas)
    gevonden: dict[str, dict] = {}
    goed = []

    for p in alle:
        voor = _deel_voor_h2(p)
        index = next((i for i, (_, t) in enumerate(voor) if t.startswith("Wilt u een Nederlands document")), None)
        # De zin kan ook verderop staan (onder een kop): dan is hij verkeerd geplaatst.
        elders = re.search(r"^Wilt u een Nederlands document gebruiken .*$", p.markdown, re.M)

        if index is None:
            if not _opzet(p) and not elders:
                continue  # bewust geen Let op-zin (er valt niets te legaliseren)
            if elders:
                _voeg_toe(gevonden, "letop:verkeerde-plek", p, "staat niet onder de intro",
                          titel="Let op-zin staat niet onder de intro",
                          toelichting="De Let op-zin hoort direct onder de intro te staan, vóór “Goed om te weten”.",
                          actie="Verplaats de Let op-zin naar onder de intro.", soort=SOORT_STRUCTUUR)
            else:
                _voeg_toe(gevonden, "letop:ontbreekt", p, "geen Let op-zin",
                          titel="Let op-zin ontbreekt",
                          toelichting="Onder elke intro staat: “Wilt u een Nederlands document gebruiken in [land]? Kijk dan op de pagina Legaliseren van Nederlandse documenten voor gebruik in het buitenland.”",
                          actie="Voeg de Let op-zin toe onder de intro.", soort=SOORT_STRUCTUUR)
            continue
        if index != len(voor) - 1:
            _voeg_toe(gevonden, "letop:verkeerde-plek", p, "na de Let op-zin staat nog tekst vóór de eerste kop",
                      titel="Let op-zin staat niet onder de intro",
                      toelichting="De Let op-zin hoort het laatste blok te zijn vóór “Goed om te weten”.",
                      actie="Verplaats de Let op-zin naar onder de intro.", soort=SOORT_STRUCTUUR)

        tekst = voor[index][1]
        m = _LETOP.match(tekst)
        if not m:
            _voeg_toe(gevonden, "letop:andere-zin", p, f"“{_afkappen(platte_tekst(tekst), 90)}”",
                      titel="Let op-zin wijkt af van de standaardzin",
                      toelichting="De Let op-zin is overal hetzelfde, op de landnaam en “in” of “op” na.",
                      actie="Gebruik de standaardzin.", soort=SOORT_SCHRIJFRICHTLIJN)
            continue

        rest = m.group("rest")
        link = _LINK.search(rest)
        zichtbaar = platte_tekst(rest).strip()
        probleem = False
        if zichtbaar != r["link_tekst"]:
            _voeg_toe(gevonden, "letop:andere-zin", p, f"“…Kijk dan op de pagina {_afkappen(zichtbaar, 70)}”",
                      titel="Let op-zin wijkt af van de standaardzin",
                      toelichting="De Let op-zin is overal hetzelfde, op de landnaam en “in” of “op” na.",
                      actie="Gebruik de standaardzin.", soort=SOORT_SCHRIJFRICHTLIJN)
            probleem = True
        if not link:
            _voeg_toe(gevonden, "letop:zonder-link", p, "geen link",
                      titel="Let op-zin heeft geen link naar Legaliseren van Nederlandse documenten",
                      toelichting=f"De titel van de pagina in de zin is altijd een link naar {r['link_pad']}.",
                      actie="Maak de paginatitel in de zin een link.", soort=SOORT_SCHRIJFRICHTLIJN)
            probleem = True
        elif _pad(link.group(2)) != r["link_pad"]:
            _voeg_toe(gevonden, "letop:andere-link", p, f"link naar {link.group(2)}",
                      titel="Let op-zin linkt naar een andere pagina",
                      toelichting=f"De link hoort naar {r['link_pad']} te gaan.",
                      actie="Zet de link goed.", soort=SOORT_SCHRIJFRICHTLIJN)
            probleem = True

        land_zin = m.group("land")
        if land_zin != land_zin.strip() or "  " in land_zin:
            _voeg_toe(gevonden, "letop:spatie-landnaam", p, f"“{land_zin}”",
                      titel="Extra spatie bij de landnaam in de Let op-zin",
                      toelichting="Er staat een spatie te veel voor of na de landnaam.",
                      actie="Haal de extra spatie weg.", soort=SOORT_SCHRIJFRICHTLIJN)
            probleem = True
        schoon = land_zin.strip()
        kop = _land_uit_kop(p)

        def kern(t: str) -> str:
            t = re.sub(r"\(.*?\)", "", t)
            return re.sub(r"^(de|het)\s+", "", t.strip(), flags=re.I).strip()

        a, b = kern(schoon), kern(kop)
        if a != b:
            vergelijk = lambda t: re.sub(r"[\s\-]+", " ", _zonder_accent(t).casefold())
            if vergelijk(a) == vergelijk(b):
                _voeg_toe(gevonden, "letop:schrijfwijze-landnaam", p, f"zin: “{schoon}” · kop: “{kop}”",
                          titel="Landnaam in de kop en in de Let op-zin is anders geschreven",
                          toelichting="Dezelfde landnaam, maar met een ander koppelteken of andere hoofdletters.",
                          actie="Schrijf de landnaam overal hetzelfde.", soort=SOORT_SCHRIJFRICHTLIJN)
                probleem = True
            elif not (vergelijk(a).startswith(vergelijk(b)) or vergelijk(b).startswith(vergelijk(a))):
                _voeg_toe(gevonden, "letop:andere-landnaam", p, f"zin: “{schoon}” · kop: “{kop}”",
                          titel="Andere landnaam in de Let op-zin dan in de kop",
                          toelichting="De zin gebruikt een afkorting of andere naam dan de kop van de pagina.",
                          actie="Beoordeel welke naam hoort.", soort=SOORT_STRUCTUUR)
                probleem = True
        if not probleem:
            goed.append((p, f"{m.group('vz')} {schoon}"))

    for g in gevonden.values():
        g["zusters"] = goed
    return _groepeer(REGEL_LETOP, CAT_LETOP, SOORT_STRUCTUUR, gevonden, len(alle))


# --- 2. opbouw ---------------------------------------------------------------------


def detecteer_opbouw(
    paginas: Iterable[Pagina],
    *,
    min_zusters: int = MIN_ZUSTERS,
    min_eensgezind: float = MIN_EENSGEZIND,
    **_: object,
) -> list[Bevinding]:
    cfg = regels()
    alle = list(paginas)
    gewoon = [p for p in alle if _opzet(p)]
    vast = cfg["vaste_blokken"]
    vast_sleutel = [_norm(b) for b in vast]
    gevonden: dict[str, dict] = {}
    koppen_gevonden: dict[str, dict] = {}
    standaard: dict[str, dict] = {}

    for p in alle:
        # Kop en kopniveaus gelden voor elke pagina, ook voor die met een eigen opzet.
        h1s = [k for k in p.koppen if k["niveau"] == 1]
        if len(h1s) != 1:
            _voeg_toe(koppen_gevonden, "kop:aantal-h1", p, f"{len(h1s)}× h1",
                      titel="Een pagina heeft precies één h1",
                      toelichting="Elke pagina heeft één h1: de paginatitel.",
                      actie="Zorg voor één h1.", soort=SOORT_STRUCTUUR)
        elif not _H1.match(p.titel):
            _voeg_toe(koppen_gevonden, "kop:h1-patroon", p, f"“{_afkappen(p.titel, 80)}”",
                      titel="H1 volgt het vaste patroon niet",
                      toelichting="De h1 is “Legaliseren van documenten uit [land] voor gebruik in Nederland”.",
                      actie="Pas de h1 aan.", soort=SOORT_SCHRIJFRICHTLIJN)
        vorige = 0
        sprongen = []
        for k in p.koppen:
            if vorige and k["niveau"] > vorige + 1:
                sprongen.append(f"h{vorige} → h{k['niveau']} “{_afkappen(str(k['tekst']), 40)}”")
            vorige = int(k["niveau"])
        if sprongen:
            _voeg_toe(koppen_gevonden, "kop:overgeslagen-niveau", p, "; ".join(sprongen),
                      titel="Kopniveau overgeslagen",
                      toelichting="Een kop staat maximaal één niveau dieper dan de vorige.",
                      actie="Pas de koppen aan zodat de niveaus op elkaar aansluiten.", soort=SOORT_STRUCTUUR)

    for p in gewoon:
        h2 = _h2_koppen(p)
        sleutels = [_norm(t) for t in h2]

        # Vaste blokken: aanwezig en in de juiste volgorde.
        for blok, sleutel in zip(vast, vast_sleutel):
            if sleutel not in sleutels:
                _voeg_toe(gevonden, f"blok-ontbreekt:{sleutel}", p, "ontbreekt",
                          titel=f"Vast blok ontbreekt: {blok}",
                          toelichting=f"Elke landenpagina heeft het blok “{blok}”.",
                          actie="Beoordeel of het blok hier bewust ontbreekt.", soort=SOORT_STRUCTUUR)
        aanwezig = [s for s in sleutels if s in vast_sleutel]
        verwacht = [s for s in vast_sleutel if s in aanwezig]
        if aanwezig != verwacht:
            _voeg_toe(gevonden, "blok-volgorde", p, " → ".join(t for t in h2 if _norm(t) in vast_sleutel),
                      titel="Vaste blokken staan in een andere volgorde",
                      toelichting="De volgorde is: " + " → ".join(vast) + ".",
                      actie="Zet de blokken in de vaste volgorde.", soort=SOORT_STRUCTUUR)
        elif sleutels and vast_sleutel[0] in sleutels and sleutels[0] != vast_sleutel[0]:
            _voeg_toe(gevonden, "blok-eerst", p, f"begint met “{h2[0]}”",
                      titel="De pagina begint niet met Goed om te weten",
                      toelichting="Na de intro en de Let op-zin volgt “Goed om te weten”, dan de stappen.",
                      actie="Zet Goed om te weten voorop.", soort=SOORT_STRUCTUUR)

        # Stapnummering: doorlopend vanaf 1, en gelijk aan het aantal in de tekst.
        stappen = [(int(m.group(1)), m.group(2)) for t in h2 if (m := re.match(r"^Stap\s*(\d+)\s*([:.\-–]?)", t))]
        if stappen:
            nummers = [n for n, _ in stappen]
            if nummers != list(range(1, len(nummers) + 1)):
                _voeg_toe(gevonden, "stap-nummering", p, "stappen: " + ", ".join(map(str, nummers)),
                          titel="Stapnummering loopt niet door vanaf 1",
                          toelichting="De stappen zijn doorlopend genummerd: Stap 1, Stap 2, enzovoort.",
                          actie="Pas de nummering aan.", soort=SOORT_STRUCTUUR)
            genoemd = re.search(r"bestaat uit (\d+) stappen", platte_tekst(p.markdown))
            if genoemd and int(genoemd.group(1)) != len(nummers):
                _voeg_toe(gevonden, "stap-aantal", p, f"tekst zegt {genoemd.group(1)}, pagina heeft {len(nummers)}",
                          titel="Aantal stappen in de tekst klopt niet met de pagina",
                          toelichting="De tekst noemt hoeveel stappen er zijn; dat aantal moet kloppen.",
                          actie="Pas de tekst of de stappen aan.", soort=SOORT_STRUCTUUR)
            scheiders = Counter(s for _, s in stappen)
            for s in scheiders:
                if s != ":":
                    _voeg_toe(gevonden, "stap-scheiding", p, f"“Stap {nummers[0]}{s}”",
                              titel="Stapkop met punt in plaats van dubbele punt",
                              toelichting="Alle andere pagina's schrijven “Stap 1: …”.",
                              actie="Schrijf “Stap 1:” met een dubbele punt.", soort=SOORT_SCHRIJFRICHTLIJN)
                    break

        # Volgorde van vertalen en legaliseren.
        vertaal = next((i for i, s in enumerate(sleutels) if "vertal" in s and "legalis" not in s), None)
        legaliseer = next((i for i, s in enumerate(sleutels)
                           if re.match(r"(laat uw document legaliseren|legalisatie door|waar laat u)", s)), None)
        if vertaal is not None and legaliseer is not None:
            omgekeerd = legaliseer < vertaal
            staat_op_lijst = p.familie_sleutel in cfg["omgekeerde_volgorde"]
            if omgekeerd and not staat_op_lijst:
                _voeg_toe(gevonden, "volgorde-omgekeerd", p, "eerst legaliseren, dan vertalen",
                          titel="Eerst legaliseren, dan vertalen (niet op de lijst met bekende landen)",
                          toelichting="Bij de meeste landen vertaalt u eerst. Alleen "
                                      + ", ".join(cfg["omgekeerde_volgorde"]) + " staan op de lijst met een omgekeerde volgorde.",
                          actie="Beoordeel of de omgekeerde volgorde bewust is en zet het land op de lijst.",
                          soort=SOORT_STRUCTUUR)
            elif staat_op_lijst and not omgekeerd:
                _voeg_toe(gevonden, "volgorde-lijst-klopt-niet", p, "eerst vertalen, dan legaliseren",
                          titel="Land staat op de lijst met omgekeerde volgorde, maar de pagina is niet omgekeerd",
                          toelichting="De lijst in regels/legaliseren.yaml is niet meer actueel, of de pagina is veranderd.",
                          actie="Controleer de pagina en pas zo nodig de lijst aan.", soort=SOORT_STRUCTUUR)

        # Onderdelen van Na legalisatie.
        na = _norm("Na legalisatie")
        if na in sleutels:
            onderdelen = [_norm(str(k["tekst"])) for k in _h3_onder(p, na)]
            verwacht_na = [_norm(o) for o in cfg["na_legalisatie"]]
            for o, s in zip(cfg["na_legalisatie"], verwacht_na):
                if s not in onderdelen:
                    _voeg_toe(gevonden, f"na-ontbreekt:{s}", p, "ontbreekt",
                              titel=f"Onderdeel van Na legalisatie ontbreekt: {o}",
                              toelichting="Na legalisatie heeft twee vaste onderdelen: " + " en ".join(f"“{x}”" for x in cfg["na_legalisatie"]) + ".",
                              actie="Voeg het onderdeel toe.", soort=SOORT_STRUCTUUR)

    # Standaardteksten: het antwoord dat bijna alle pagina's geven is de norm.
    teksten: list[tuple[str, str | None, str, str]] = [
        ("Na legalisatie", o, _norm("Na legalisatie"), _norm(o)) for o in cfg["na_legalisatie"]
    ] + [("Contact", None, _norm("Contact"), None)]
    for h2_naam, h3_naam, h2_sleutel, h3_sleutel in teksten:
        label = h3_naam or h2_naam
        per_pagina = {}
        for p in gewoon:
            t = _blok_tekst(p, h2_sleutel, h3_sleutel)
            if t:
                per_pagina[p.url] = (p, " ".join(t.split()))
        if len(per_pagina) < min_zusters:
            continue
        telling = Counter(t for _, t in per_pagina.values())
        norm, aantal = telling.most_common(1)[0]
        if aantal / len(per_pagina) < min_eensgezind:
            continue
        zusters = [(p, _afkappen(t, 90)) for p, t in per_pagina.values() if t == norm]
        for p, t in per_pagina.values():
            if t != norm:
                _voeg_toe(standaard, f"standaardtekst:{_norm(label)}", p, f"“{_afkappen(t, 160)}”",
                          titel=f"Standaardtekst wijkt af: {label}",
                          toelichting=f"Op {aantal} van de {len(per_pagina)} pagina's staat bij “{label}” dezelfde tekst: “{_afkappen(norm, 140)}”",
                          actie="Beoordeel of de afwijking bewust is (soms hoort er een landspecifieke aanvulling).",
                          soort=SOORT_STRUCTUUR, zusters=zusters, zekerheid="middel")

    uit = []
    uit += _groepeer(REGEL_OPBOUW, CAT_OPBOUW, SOORT_STRUCTUUR, gevonden, len(gewoon))
    uit += _groepeer(REGEL_OPBOUW, CAT_KOPPEN, SOORT_STRUCTUUR, koppen_gevonden, len(alle))
    uit += _groepeer(REGEL_OPBOUW, CAT_STANDAARD, SOORT_STRUCTUUR, standaard, len(gewoon))
    return uit


def _h3_onder(pagina: Pagina, h2_sleutel: str) -> list[dict]:
    """De h3-koppen onder één h2."""
    uit: list[dict] = []
    erin = False
    for k in pagina.koppen:
        if k["niveau"] == 2:
            erin = _norm(str(k["tekst"])) == h2_sleutel
        elif erin and k["niveau"] == 3:
            uit.append(k)
    return uit


# --- 3. Meer over legaliseren -------------------------------------------------------


def _noemt_apostille(pagina: Pagina) -> bool:
    """Noemt de pagina een apostille als manier om te legaliseren? (Zonder het Meer-blok.)"""
    kop = "## Meer over legaliseren"
    body = pagina.markdown.split(kop, 1)[0]
    return "apostille" in platte_tekst(body).casefold()


def _slug(naam: str) -> str:
    naam = _zonder_accent(naam).casefold()
    naam = re.sub(r"\(.*?\)", "", naam)
    return re.sub(r"[^a-z0-9]+", "-", naam).strip("-")


def apostille_slugs(markdown: str) -> set[str]:
    """De landen uit de lijst "Landen die meedoen met het Apostilleverdrag", als paginasleutel."""
    deel = markdown.split("## Landen die meedoen met het Apostilleverdrag", 1)
    if len(deel) < 2:
        return set()
    deel = re.split(r"\n## ", deel[1])[0]
    uit = set()
    for m in re.finditer(r"^-\s+(.+)$", deel, re.M):
        naam = re.split(r"[.(]", m.group(1), maxsplit=1)[0].strip()
        if naam:
            uit.add(_slug(naam))
    return uit


def detecteer_meer(
    paginas: Iterable[Pagina],
    *,
    referentie: dict | None = None,
    **_: object,
) -> list[Bevinding]:
    """Links onder Meer over legaliseren: de juiste voor dit land, en geen andere."""
    cfg = regels()
    mc = cfg["meer_over_legaliseren"]
    blok = _norm("Meer over legaliseren")
    alle = [p for p in paginas if _opzet(p)]
    op_lijst = apostille_slugs((referentie or {}).get("apostille_landen", ""))
    gevonden: dict[str, dict] = {}
    n = 0

    for p in alle:
        if blok not in [_norm(t) for t in _h2_koppen(p)]:
            continue  # een ontbrekend blok meldt legaliseren_opbouw
        n += 1
        paden = {_pad(l["url"]) for l in p.links if _norm(l["sectie"]) == blok}
        noemt = _noemt_apostille(p)
        niet_erkend = p.familie_sleutel in cfg["apostille_niet_erkend"]
        heeft_hulp = any(mc["bemiddeling_sectie"].casefold() in t.casefold() for t in _h2_koppen(p))
        verwacht = {_pad(x) for x in mc["altijd"]}
        apostille = {_pad(x) for x in mc["apostille"]}
        bemiddeling = _pad(mc["bemiddeling"])
        if noemt and not niet_erkend:
            verwacht |= apostille
        if heeft_hulp:
            verwacht.add(bemiddeling)

        for pad in sorted(verwacht - paden):
            if pad in apostille:
                naam = "Wat is een apostille?" if pad.endswith("/apostille") else "In welke landen is een apostille geldig?"
                _voeg_toe(gevonden, f"meer-mist:{pad}", p, "pagina noemt een apostille, link ontbreekt",
                          titel=f"Apostille-link ontbreekt onder Meer over legaliseren: {naam}",
                          toelichting="De pagina noemt een apostille als manier om te legaliseren. Dan horen de links “Wat is een apostille?” en “In welke landen is een apostille geldig?” onder Meer over legaliseren te staan.",
                          actie="Voeg de link toe.", soort=SOORT_STRUCTUUR)
            elif pad == bemiddeling:
                _voeg_toe(gevonden, f"meer-mist:{pad}", p, "pagina heeft de sectie Hulp nodig…, link ontbreekt",
                          titel="Link naar Hulp bij het opvragen en laten legaliseren ontbreekt onder Meer over legaliseren",
                          toelichting="De pagina heeft de sectie “Hulp nodig bij het opvragen en legaliseren?”. Dan hoort de link naar de bemiddeling door het CDC ook onder Meer over legaliseren te staan.",
                          actie="Voeg de link toe.", soort=SOORT_STRUCTUUR)
            else:
                _voeg_toe(gevonden, f"meer-mist:{pad}", p, "link ontbreekt",
                          titel=f"Vaste link ontbreekt onder Meer over legaliseren: {pad}",
                          toelichting="Deze link staat onder Meer over legaliseren op elke landenpagina.",
                          actie="Voeg de link toe.", soort=SOORT_STRUCTUUR)

        toegestaan = {_pad(x) for x in mc["altijd"]} | apostille | {bemiddeling}
        for pad in sorted(paden - toegestaan):
            _voeg_toe(gevonden, f"meer-extra:{pad}", p, f"link naar {pad}",
                      titel=f"Onverwachte link onder Meer over legaliseren: {pad}",
                      toelichting="Onder Meer over legaliseren staan alleen de vaste links.",
                      actie="Beoordeel of de link hier hoort.", soort=SOORT_STRUCTUUR)
        if (paden & apostille) and not noemt:
            _voeg_toe(gevonden, "meer-apostille-te-veel", p, "apostille-links, pagina noemt geen apostille",
                      titel="Apostille-links onder Meer over legaliseren, maar de pagina noemt geen apostille",
                      toelichting="De apostille-links horen alleen bij landen waar legaliseren met een apostille kan.",
                      actie="Haal de links weg of beschrijf de apostille op de pagina.", soort=SOORT_STRUCTUUR)
        if bemiddeling in paden and not heeft_hulp:
            _voeg_toe(gevonden, "meer-bemiddeling-te-veel", p, "link naar bemiddeling, geen sectie Hulp nodig…",
                      titel="Link naar bemiddeling door het CDC, maar de pagina heeft de sectie Hulp nodig niet",
                      toelichting="De link naar Hulp bij het opvragen en laten legaliseren hoort bij de sectie “Hulp nodig bij het opvragen en legaliseren?”.",
                      actie="Beoordeel of de sectie of de link moet vervallen.", soort=SOORT_STRUCTUUR)

        # Tweede mening: de officiële lijst van apostille-landen.
        if op_lijst and not niet_erkend:
            staat = p.familie_sleutel in op_lijst or any(p.familie_sleutel.startswith(s + "-") for s in op_lijst)
            if staat and not noemt:
                _voeg_toe(gevonden, "lijst-zonder-apostille", p, "op de apostille-lijst, pagina noemt geen apostille",
                          titel="Land staat op de lijst van apostille-landen, maar de pagina noemt geen apostille",
                          toelichting="Op /legaliseren/landen-apostille staat dit land als apostille-land.",
                          actie="Controleer of de pagina de apostille moet beschrijven.", soort=SOORT_INHOUDELIJK)
    return _groepeer(REGEL_MEER, CAT_MEER, SOORT_STRUCTUUR, gevonden, n)


# --- 4. ambassadestap ---------------------------------------------------------------

_AMBASSADE_KOP = re.compile(
    r"^legalisatie door (?:de|het) (?:nederlandse|consulair dienstencentrum)|nederlandse ambassade in|\bcdc\) of de nederlandse"
)


def ambassade_stap(pagina: Pagina) -> str | None:
    """De h2 van de stap waarin de Nederlandse ambassade (of het CDC) legaliseert."""
    for t in _h2_koppen(pagina):
        if _AMBASSADE_KOP.search(_norm(t)):
            return t
    return None


def detecteer_ambassade(paginas: Iterable[Pagina], **_: object) -> list[Bevinding]:
    cfg = regels()
    onderdelen = cfg["ambassade_onderdelen"]
    bewust = cfg["bewuste_afwijkingen_ambassade"]
    alle = [p for p in paginas if _opzet(p)]
    gevonden: dict[str, dict] = {}
    met_stap = []

    for p in alle:
        stap = ambassade_stap(p)
        h3 = {_norm(str(k["tekst"])) for k in p.koppen if k["niveau"] == 3}
        if stap is None:
            aanwezig = [o for o in onderdelen if _norm(o) in h3]
            if aanwezig:
                _voeg_toe(gevonden, "ambassade-onderdelen-zonder-stap", p, "heeft: " + ", ".join(aanwezig),
                          titel="Onderdelen van de ambassadestap, maar geen stap met legalisatie door de ambassade",
                          toelichting="“Hoe maakt u een afspraak?”, “Hoeveel moet u betalen?” en “Hoelang duurt het?” horen onder een stap waarin de Nederlandse ambassade legaliseert.",
                          actie="Beoordeel of de stap een andere titel heeft gekregen.", soort=SOORT_STRUCTUUR)
            continue
        met_stap.append(p)
        toegestaan = {_norm(x) for x in bewust.get(p.familie_sleutel, [])}
        for o in onderdelen:
            if _norm(o) not in h3 and _norm(o) not in toegestaan:
                _voeg_toe(gevonden, f"ambassade-mist:{_norm(o)}", p, f"stap “{_afkappen(stap, 60)}” heeft het onderdeel niet",
                          titel=f"Onderdeel ontbreekt in de ambassadestap: {o}",
                          toelichting="Waar de Nederlandse ambassade legaliseert, staan altijd drie onderdelen: afspraak, kosten en duur.",
                          actie="Voeg het onderdeel toe, of leg vast dat het bewust ontbreekt (regels/legaliseren.yaml).",
                          soort=SOORT_STRUCTUUR)
        # Het afspraakonderdeel zonder link is een doodlopend advies.
        if _norm(onderdelen[0]) in h3:
            tekst = _h3_tekst_raw(p, _norm(onderdelen[0]))
            if tekst is not None and not _LINK.search(tekst):
                _voeg_toe(gevonden, "ambassade-afspraak-zonder-link", p, "geen link in “Hoe maakt u een afspraak?”",
                          titel="Afspraakonderdeel van de ambassadestap heeft geen link",
                          toelichting="Bij “Hoe maakt u een afspraak?” staat een link naar het maken van een afspraak.",
                          actie="Voeg de link toe.", soort=SOORT_STRUCTUUR, zekerheid="middel")
    for g in gevonden.values():
        g["zusters"] = [(p, "heeft de ambassadestap") for p in met_stap]
    return _groepeer(REGEL_AMBASSADE, CAT_AMBASSADE, SOORT_STRUCTUUR, gevonden, len(alle))


def _h3_tekst_raw(pagina: Pagina, h3_sleutel: str) -> str | None:
    """De ruwe markdown onder een h3, met links, tot de volgende kop."""
    delen: list[str] = []
    erin = False
    for soort, tekst in blokken(pagina.markdown):
        if soort.startswith("kop"):
            if erin:
                break
            erin = soort == "kop3" and _norm(tekst) == h3_sleutel
        elif erin:
            delen.append(tekst)
    return "\n".join(delen) if erin or delen else None


# --- 5. links -----------------------------------------------------------------------

# Een blokkade voor robots of een tijdelijk probleem is geen kapotte link.
_NIET_TE_CONTROLEREN = {401, 403, 429, 999}
_KAPOT = {404, 410}
_VAGE_LINKTEKST = re.compile(r"^(klik hier|hier|link|lees meer|meer informatie|deze link|https?://\S+|www\.\S+)$", re.I)


def detecteer_links(paginas: Iterable[Pagina], **_: object) -> list[Bevinding]:
    """Links met een foutstatus, gegroepeerd per URL, en linkteksten die niets zeggen."""
    alle = list(paginas)
    per_url: dict[str, list[tuple[Pagina, dict]]] = defaultdict(list)
    vaag: list[tuple[Pagina, str]] = []
    onduidelijk: dict[str, list[tuple[Pagina, dict]]] = defaultdict(list)
    for p in alle:
        for l in p.links:
            if _VAGE_LINKTEKST.match(l["tekst"].strip()):
                vaag.append((p, f"“{_afkappen(l['tekst'], 40)}” → {_afkappen(l['url'], 60)}"))
            status = l.get("status")
            if status in (None, 200):
                continue
            url = urllib.parse.urljoin(p.url, l["url"])
            if status in _KAPOT or (isinstance(status, int) and status >= 500) or status == "dns":
                per_url[url].append((p, l))
            else:
                onduidelijk[url].append((p, l))

    bevindingen: list[Bevinding] = []
    for url, leden in sorted(per_url.items()):
        status = leden[0][1]["status"]
        omschrijving = f"HTTP {status}" if isinstance(status, int) else "domein bestaat niet"
        bevindingen.append(
            _meld(
                regel_id=REGEL_LINKS, soort=SOORT_SCHRIJFRICHTLIJN, categorie=CAT_LINKS,
                titel=f"Link werkt niet ({omschrijving}): {_afkappen(url, 80)}",
                sleutel=f"link:{url}",
                afwijkend=[(p, f"“{_afkappen(l['tekst'], 50)}” onder {l['sectie'] or 'de intro'}") for p, l in leden],
                n=len(alle),
                toelichting="De link gaf bij de controle geen werkende pagina terug.",
                actie="Vervang of verwijder de link.",
                zekerheid="hoog" if status in _KAPOT or status == "dns" else "middel",
            )
        )
    if onduidelijk:
        per_pagina: dict[str, tuple[Pagina, list[str]]] = {}
        for url, leden in onduidelijk.items():
            for p, l in leden:
                per_pagina.setdefault(p.url, (p, []))[1].append(f"{urllib.parse.urlsplit(url).hostname} ({l['status']})")
        bevindingen.append(
            _meld(
                regel_id=REGEL_LINKS, soort=SOORT_STRUCTUUR, categorie=CAT_LINKS,
                titel="Links die niet automatisch te controleren waren",
                sleutel="links-niet-te-controleren",
                afwijkend=[(p, "; ".join(sorted(set(h)))) for p, h in per_pagina.values()],
                n=len(alle),
                toelichting="Deze sites weigerden het verzoek (403 of 429), gaven een time-out of een andere fout. Dat betekent meestal dat de site robots blokkeert, niet dat de link kapot is.",
                actie="Open de links een keer handmatig in de browser.",
                zekerheid="laag",
            )
        )
    if vaag:
        bevindingen.append(
            _meld(
                regel_id=REGEL_LINKS, soort=SOORT_SCHRIJFRICHTLIJN, categorie=CAT_LINKS,
                titel="Linktekst zegt niet waar de link naartoe gaat",
                sleutel="linktekst-vaag",
                afwijkend=vaag, n=len(alle),
                toelichting="Linkteksten als “hier” of een kaal webadres zeggen niet wat de bezoeker krijgt.",
                actie="Gebruik de naam van de pagina als linktekst.",
            )
        )
    return bevindingen


# --- 6. spelling en typografie -------------------------------------------------------

_ZONDER_PUNT = {"bijv", "enz", "resp", "etc", "vgl", "zgn", "evt", "ca", "nr", "mr", "dr", "drs", "ir", "bv", "dhr", "mevr"}
_DUBBEL_TOEGESTAAN = {"had", "dat", "wie", "die", "wat", "er"}

_TYPOGRAFIE = [
    ("spatie-voor-leesteken", "Spatie voor een leesteken",
     re.compile(r"(?<=[\w)]) +(?=[?!,;:](?:\s|$))|(?<=[a-zà-ÿ)]) +\.(?=\s|$)"),
     "Er staat een spatie vóór een vraagteken, komma of ander leesteken."),
    ("dubbele-spatie", "Dubbele spatie",
     re.compile(r"(?<=\S)  +(?=\S)"),
     "Er staan twee spaties achter elkaar."),
    ("geen-spatie-na-punt", "Spatie na het punt ontbreekt",
     re.compile(r"\b[a-zà-ÿ]{3,}\.[A-Z][a-zà-ÿ]{2,}"),
     "Na een punt staat een spatie."),
    ("kleine-letter-na-punt", "Zin begint met een kleine letter",
     re.compile(r"\b(?!(?:%s)\b)[a-zà-ÿ]{4,}[.?!] [a-zà-ÿ]" % "|".join(sorted(_ZONDER_PUNT))),
     "Een nieuwe zin begint met een hoofdletter."),
    ("dubbel-woord", "Woord twee keer achter elkaar",
     # Twee gelijke woorden, tenzij het tweede met een hoofdletter begint (Pago Pago).
     re.compile(r"\b(?!\S+ (?-i:[A-ZÀ-Þ]))([A-Za-zÀ-ÿ]{2,}) \1\b", re.I),
     "Hetzelfde woord staat twee keer achter elkaar."),
]
_WOORD = re.compile(r"[A-Za-zÀ-ÿ]{5,}")
MIN_PAGINAS_NORM = 8


def _tekstregels(pagina: Pagina, *, zonder_letop: bool = False) -> list[str]:
    """Regels om op te controleren: platte tekst zonder code, adressen en de YAML."""
    uit = []
    for regel in pagina.markdown.splitlines():
        if zonder_letop and regel.startswith("Wilt u een Nederlands document gebruiken"):
            continue  # daar meldt legaliseren_letop de spatiefouten zelf
        regel = re.sub(r"https?://\S+|www\.\S+", "", platte_tekst(regel))
        regel = regel.rstrip()  # twee spaties aan het eind is een markdown-regeleinde
        if regel.strip():
            uit.append(regel)
    return uit


def _afstand_een(a: str, b: str) -> bool:
    """Verschillen a en b precies één teken (invoegen, weglaten, wisselen, vervangen)?"""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        verschil = [i for i in range(len(a)) if a[i] != b[i]]
        return len(verschil) == 1 or (
            len(verschil) == 2 and verschil[1] == verschil[0] + 1
            and a[verschil[0]] == b[verschil[1]] and a[verschil[1]] == b[verschil[0]]
        )
    kort, lang = (a, b) if len(a) < len(b) else (b, a)
    i = next((i for i in range(len(kort)) if kort[i] != lang[i]), len(kort))
    return kort[i:] == lang[i + 1 :]


def _binnenin(a: str, b: str) -> bool:
    """Zit het verschil midden in het woord? Verschillen aan het begin of eind zijn
    meestal een andere vorm van een goed woord (aanvrager/aanvragen, waarom/daarom)."""
    voor = next((i for i in range(min(len(a), len(b))) if a[i] != b[i]), min(len(a), len(b)))
    achter = next((i for i in range(min(len(a), len(b))) if a[-1 - i] != b[-1 - i]), min(len(a), len(b)))
    return voor >= 2 and achter >= 2


def _verwijderingen(woord: str) -> set[str]:
    return {woord[:i] + woord[i + 1 :] for i in range(len(woord))} | {woord}


def detecteer_tekst(
    paginas: Iterable[Pagina],
    *,
    min_zusters: int = MIN_ZUSTERS,
    **_: object,
) -> list[Bevinding]:
    """Spatiefouten en woorden die op één pagina staan en één letter afwijken van een gewoon woord.

    Een woordenlijst is hier ruis: landen, steden en instanties zijn geen Nederlands. De
    norm is de rest van de site: een woord dat op minstens 8 pagina's staat is goed gespeld,
    en een woord dat op één pagina staat en één letter van zo'n woord afwijkt is verdacht.
    """
    alle = list(paginas)
    n = len(alle)
    gevonden: dict[str, dict] = {}

    for sleutel, titel, patroon, uitleg in _TYPOGRAFIE:
        for p in alle:
            treffers = []
            for regel in _tekstregels(p, zonder_letop=sleutel in ("spatie-voor-leesteken", "dubbele-spatie")):
                for m in patroon.finditer(regel):
                    begin = max(m.start() - 25, 0)
                    treffers.append("…" + regel[begin : m.end() + 25].strip() + "…")
            if treffers:
                _voeg_toe(gevonden, f"typografie:{sleutel}", p, "; ".join(f"“{t}”" for t in treffers[:3]),
                          titel=titel, toelichting=uitleg, actie="Corrigeer de plek in het CMS.",
                          soort=SOORT_SCHRIJFRICHTLIJN)

    # Tikfouten, tegen de eigen woorden van de familie.
    if n >= MIN_PAGINAS_NORM:
        pagina_aantal: Counter = Counter()
        kleine_vorm: set[str] = set()
        context: dict[tuple[str, str], str] = {}
        for p in alle:
            woorden = set()
            for regel in _tekstregels(p):
                for m in _WOORD.finditer(regel):
                    w = m.group(0)
                    woorden.add(w.casefold())
                    if w == w.casefold():
                        kleine_vorm.add(w)
                        context.setdefault((p.url, w), regel[max(m.start() - 30, 0) : m.end() + 30].strip())
            pagina_aantal.update(woorden)
        toegestaan = {w.casefold() for w in regels().get("spelling_toegestaan", [])}
        gewoon = {w for w, c in pagina_aantal.items() if c >= MIN_PAGINAS_NORM}
        index: dict[str, set[str]] = defaultdict(set)
        for w in gewoon:
            for sleutel in _verwijderingen(w):
                index[sleutel].add(w)
        for p in alle:
            for (url, w), regel in context.items():
                if url != p.url or pagina_aantal[w] != 1 or w in toegestaan or w in gewoon:
                    continue
                buren = {b for s in _verwijderingen(w) for b in index.get(s, ())}
                buren = sorted(b for b in buren if _afstand_een(w, b) and _binnenin(w, b))
                if buren:
                    _voeg_toe(gevonden, f"tikfout:{w}", p, f"“…{regel}…”",
                              titel=f"Mogelijke tikfout: “{w}” (bedoeld: “{buren[0]}”?)",
                              toelichting=f"Het woord “{w}” staat alleen op deze pagina; “{buren[0]}” staat op {pagina_aantal[buren[0]]} pagina's.",
                              actie="Controleer de spelling.", soort=SOORT_SCHRIJFRICHTLIJN, zekerheid="laag")
    return _groepeer(REGEL_TEKST, CAT_TEKST, SOORT_SCHRIJFRICHTLIJN, gevonden, n)
