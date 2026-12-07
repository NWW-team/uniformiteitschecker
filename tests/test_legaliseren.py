"""De detectoren voor de legaliseren-landenpagina's, op echte pagina's als markdown."""

import json
import pathlib
import tempfile
import unittest
from unittest import mock

from checker.bronnen import links as linkcontrole
from checker.bronnen import markdown as md
from checker.bronnen import ophalen
from checker.detectie import legaliseren as L
from checker.detectie import register
from checker.model import Pagina

from . import hulp

LAND = "landen-apostille"
REFERENTIE = {"apostille_landen": hulp.lees_legaliseren(LAND)}


def _met(bevindingen, tekst):
    return [b for b in bevindingen if tekst in b.titel]


def _p(land, vervang=None):
    """De pagina van `land`, met een of meer tekstvervangingen."""
    tekst = hulp.lees_legaliseren(land)
    for oud, nieuw in (vervang or []):
        assert oud in tekst, f"{oud!r} staat niet in {land}"
        tekst = tekst.replace(oud, nieuw, 1)
    return hulp.legaliseren_pagina(land, markdown=tekst)


def _kopie(pagina: Pagina, sleutel: str) -> Pagina:
    """Dezelfde pagina onder een andere landsleutel: genoeg zusters voor de norm."""
    return hulp.legaliseren_pagina(sleutel, markdown=pagina.markdown)


class TestMarkdownUitlezen(unittest.TestCase):
    def test_metadata_koppen_en_secties(self):
        p = _p("egypte")
        self.assertEqual(p.titel, "Legaliseren van documenten uit Egypte voor gebruik in Nederland")
        self.assertEqual(p.metadata["countries"], ["EGY"])
        self.assertIn("last_updated", p.metadata)
        self.assertEqual([k["niveau"] for k in p.koppen][:3], [1, 2, 2])
        stappen = [s.stap for s in p.secties if s.stap and not s.titel]
        self.assertTrue(stappen[1].startswith("Stap 1"))
        mee = next(s for s in p.secties if s.titel == "Hoe maakt u een afspraak?")
        self.assertTrue(mee.stap.startswith("Stap 3"))
        self.assertEqual(mee.niveau, 3)

    def test_links_kennen_hun_kop(self):
        p = _p("duitsland")
        meer = [l for l in p.links if l["sectie"] == "Meer over legaliseren"]
        self.assertIn("/legaliseren/apostille", {l["url"] for l in meer})
        letop = [l for l in p.links if l["url"] == "/legaliseren/nederlandse-documenten"]
        self.assertEqual(letop[0]["sectie"], "")

    def test_markdown_zonder_metadata_blijft_leesbaar(self):
        p = hulp.legaliseren_pagina("x", markdown="# Titel\n\nTekst met [link](/pad).\n")
        self.assertEqual(p.titel, "Titel")
        self.assertEqual(p.links[0]["url"], "/pad")

    def test_snapshot_ronde_en_oude_snapshots(self):
        p = _p("canada")
        terug = Pagina.uit_dict(json.loads(p.naar_json()))
        self.assertEqual(terug.links, p.links)
        # Een snapshot van vóór deze velden had ze niet; dat mag niet breken.
        oud = json.loads(p.naar_json())
        for sleutel in ("links", "markdown", "metadata"):
            oud.pop(sleutel)
        self.assertEqual(Pagina.uit_dict(oud).links, [])

    def test_markdown_krijgt_een_eigen_cache(self):
        url = "https://example.org/x"
        self.assertNotEqual(ophalen._cachepad(url), ophalen._cachepad(url, True))


class TestLetOp(unittest.TestCase):
    def test_goede_pagina_geeft_geen_signaal(self):
        self.assertEqual(L.detecteer_letop([_p("duitsland")]), [])

    def test_eilandland_met_op_is_goed(self):
        self.assertEqual(L.detecteer_letop([_p("bahamas")]), [])

    def test_ontbrekende_link_is_een_fout(self):
        b = L.detecteer_letop([_p("canada")])
        self.assertEqual(len(_met(b, "heeft geen link")), 1)
        self.assertEqual(b[0].eigenaar, "webredactie")

    def test_extra_spatie_bij_de_landnaam(self):
        b = L.detecteer_letop([_p("grenada")])
        self.assertEqual(len(_met(b, "Extra spatie")), 1)

    def test_andere_landnaam_dan_in_de_kop(self):
        b = L.detecteer_letop([_p("verenigde-arabische-emiraten")])
        self.assertEqual(len(_met(b, "Andere landnaam")), 1)
        self.assertEqual(_met(b, "Andere landnaam")[0].eigenaar, "beoordelen")

    def test_pagina_zonder_zin_en_met_eigen_opzet_is_goed(self):
        self.assertEqual(L.detecteer_letop([_p("heilige-stoel")]), [])

    def test_ontbrekende_zin_op_gewone_pagina(self):
        zonder = _p("duitsland", [("Wilt u een Nederlands document gebruiken in Duitsland?", "Iets anders over Duitsland?")])
        b = L.detecteer_letop([zonder])
        self.assertTrue(_met(b, "wijkt af") or _met(b, "ontbreekt"))

    def test_verkeerde_plek(self):
        p = _p("duitsland")
        regel = next(r for r in p.markdown.splitlines() if r.startswith("Wilt u een Nederlands"))
        verplaatst = p.markdown.replace(regel + "\n\n", "").replace("## Contact", regel + "\n\n## Contact")
        b = L.detecteer_letop([hulp.legaliseren_pagina("duitsland", markdown=verplaatst)])
        self.assertEqual(len(_met(b, "niet onder de intro")), 1)

    def test_afgekorte_zin_en_andere_link(self):
        kort = _p("duitsland", [("voor gebruik in het buitenland](", "](")])
        self.assertEqual(len(_met(L.detecteer_letop([kort]), "wijkt af van de standaardzin")), 1)
        andere = _p("duitsland", [("(/legaliseren/nederlandse-documenten)", "(/legaliseren/apostille)")])
        self.assertEqual(len(_met(L.detecteer_letop([andere]), "andere pagina")), 1)


class TestOpbouw(unittest.TestCase):
    def _alles(self, *landen):
        return [_p(l) for l in landen]

    def test_contact_en_meer_omgedraaid(self):
        b = L.detecteer_opbouw([_p("chili")])
        self.assertEqual(len(_met(b, "andere volgorde")), 1)

    def test_ontbrekend_blok(self):
        zonder = _p("duitsland", [("## Contact", "## Iets anders")])
        b = L.detecteer_opbouw([zonder])
        self.assertEqual(len(_met(b, "Vast blok ontbreekt: Contact")), 1)

    def test_pagina_met_eigen_opzet_hoeft_de_blokken_niet(self):
        b = L.detecteer_opbouw([_p("heilige-stoel"), _p("somalie")])
        self.assertEqual(_met(b, "Vast blok"), [])

    def test_stapnummering_en_aantal(self):
        b = L.detecteer_opbouw([_p("oekraine")])
        self.assertEqual(len(_met(b, "Stapnummering")), 1)
        self.assertEqual(len(_met(b, "Aantal stappen")), 1)

    def test_punt_in_plaats_van_dubbele_punt(self):
        b = L.detecteer_opbouw([_p("egypte", [("## Stap 2:", "## Stap 2.")])])
        self.assertEqual(len(_met(b, "dubbele punt")), 1)

    def test_bekende_omgekeerde_volgorde_is_geen_signaal(self):
        b = L.detecteer_opbouw([_p("japan")])
        self.assertEqual(_met(b, "vertalen"), [])

    def test_onbekende_omgekeerde_volgorde_wel(self):
        # Japan onder een andere naam: eerst legaliseren, niet op de lijst.
        b = L.detecteer_opbouw([_kopie(_p("japan"), "ergens")])
        self.assertEqual(len(_met(b, "Eerst legaliseren, dan vertalen")), 1)

    def test_overgeslagen_kopniveau(self):
        p = _p("duitsland", [("### Controle van uw document in Nederland", "#### Controle van uw document in Nederland")])
        self.assertEqual(len(_met(L.detecteer_opbouw([p]), "Kopniveau overgeslagen")), 1)

    def test_standaardtekst_die_afwijkt(self):
        basis = _p("duitsland")
        zusters = [_kopie(basis, f"land-{i}") for i in range(6)]
        afwijkend = hulp.legaliseren_pagina("afwijkend", markdown=basis.markdown.replace(
            "Hoelang uw document of legalisatiestempel geldig is, verschilt per organisatie.",
            "Het document is een jaar geldig."))
        b = L.detecteer_opbouw(zusters + [afwijkend])
        gevonden = _met(b, "Standaardtekst wijkt af")
        self.assertEqual(len(gevonden), 1)
        self.assertEqual([u.rsplit("/", 1)[-1] for u in gevonden[0].urls], ["afwijkend"])


class TestMeerOverLegaliseren(unittest.TestCase):
    def test_apostille_land_met_links_is_goed(self):
        self.assertEqual(L.detecteer_meer([_p("duitsland")], referentie=REFERENTIE), [])

    def test_apostille_zonder_links_is_een_fout(self):
        b = L.detecteer_meer([_p("canada")], referentie=REFERENTIE)
        self.assertEqual(len(_met(b, "Wat is een apostille?")), 1)
        self.assertEqual(len(_met(b, "In welke landen is een apostille geldig?")), 1)

    def test_land_zonder_apostille_heeft_geen_links_nodig(self):
        self.assertEqual(L.detecteer_meer([_p("egypte")], referentie=REFERENTIE), [])

    def test_apostille_links_bij_een_land_zonder_apostille(self):
        p = _p("egypte", [("-   [Landen waar het Consulair", "-   [Wat is een apostille?](/legaliseren/apostille)\n-   [In welke landen is een apostille geldig?](/legaliseren/landen-apostille)\n-   [Landen waar het Consulair")])
        b = L.detecteer_meer([p], referentie=REFERENTIE)
        self.assertEqual(len(_met(b, "noemt geen apostille")), 1)

    def test_niet_erkende_apostille_is_geen_fout(self):
        # Bangladesh noemt de apostille wel, maar erkent hem niet: geen links nodig.
        self.assertEqual(L.detecteer_meer([_p("bangladesh")], referentie=REFERENTIE), [])

    def test_bemiddeling_hoort_bij_de_sectie(self):
        b = L.detecteer_meer([_p("chili"), _p("japan")], referentie=REFERENTIE)
        self.assertTrue(_met(b, "heeft de sectie Hulp nodig niet") or _met(b, "Onverwachte link"))

    def test_onverwachte_link(self):
        p = _p("duitsland", [("-   [Wat is legaliseren?](/legaliseren/wat-is-legaliseren)", "-   [Wat is legaliseren?](/legaliseren/wat-is-legaliseren)\n-   [Iets anders](/iets-anders)")])
        b = L.detecteer_meer([p], referentie=REFERENTIE)
        self.assertEqual(len(_met(b, "Onverwachte link")), 1)

    def test_chili_heeft_alleen_een_volgordeprobleem_geen_extra_link(self):
        # De link naar /contact staat bij Chili onder Contact, dat daar na Meer komt.
        self.assertEqual(_met(L.detecteer_meer([_p("chili")], referentie=REFERENTIE), "Onverwachte link"), [])

    def test_lijst_van_apostille_landen_uitlezen(self):
        landen = L.apostille_slugs(hulp.lees_legaliseren(LAND))
        self.assertIn("duitsland", landen)
        self.assertIn("canada", landen)
        self.assertNotIn("egypte", landen)

    def test_land_op_de_lijst_zonder_apostille_op_de_pagina(self):
        p = _p("duitsland")
        zonder = hulp.legaliseren_pagina("duitsland", markdown=p.markdown.replace("apostille", "stempel").replace("Apostille", "Stempel"))
        b = L.detecteer_meer([zonder], referentie=REFERENTIE)
        self.assertEqual(len(_met(b, "staat op de lijst van apostille-landen")), 1)


class TestAmbassade(unittest.TestCase):
    def test_complete_stap_is_goed(self):
        self.assertEqual(L.detecteer_ambassade([_p("egypte")]), [])

    def test_bewuste_afwijkingen_zijn_geen_fout(self):
        self.assertEqual(L.detecteer_ambassade([_p("cuba"), _p("verenigde-arabische-emiraten")]), [])

    def test_ontbrekend_onderdeel_op_een_ander_land(self):
        p = _p("egypte", [("### Hoeveel moet u betalen?", "### Wat kost het?")])
        b = L.detecteer_ambassade([p])
        self.assertEqual(len(_met(b, "Hoeveel moet u betalen?")), 1)

    def test_onderdelen_zonder_ambassadestap(self):
        p = _p("egypte", [("## Stap 3: Legalisatie door de Nederlandse ambassade in Caïro", "## Stap 3: Iets anders")])
        self.assertEqual(len(_met(L.detecteer_ambassade([p]), "geen stap met legalisatie")), 1)

    def test_afspraakonderdeel_zonder_link(self):
        import re

        p = _p("egypte")
        tekst = re.sub(r"(### Hoe maakt u een afspraak\?\n\n)(.*?)(\n###)", lambda m: m.group(1) + re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", m.group(2)) + m.group(3), p.markdown, count=1, flags=re.S)
        b = L.detecteer_ambassade([hulp.legaliseren_pagina("egypte", markdown=tekst)])
        self.assertEqual(len(_met(b, "geen link")), 1)

    def test_ambassadestappen_worden_herkend(self):
        self.assertIsNotNone(L.ambassade_stap(_p("egypte")))
        self.assertIsNotNone(L.ambassade_stap(_p("cuba")))
        self.assertIsNone(L.ambassade_stap(_p("canada")))


class TestLinks(unittest.TestCase):
    def test_kapotte_links_worden_per_url_gebundeld(self):
        a, b = _p("canada"), _p("duitsland")
        for p in (a, b):
            p.links = [{"tekst": "x", "url": "https://kapot.example/y", "sectie": "Contact", "status": 404}]
        gevonden = L.detecteer_links([a, b])
        self.assertEqual(len(gevonden), 1)
        self.assertEqual(len(gevonden[0].urls), 2)

    def test_blokkade_is_geen_kapotte_link(self):
        p = _p("canada")
        p.links = [{"tekst": "x", "url": "https://hcch.example/", "sectie": "", "status": 403}]
        gevonden = L.detecteer_links([p])
        self.assertEqual([b.zekerheid for b in gevonden], ["laag"])
        self.assertNotIn("werkt niet", gevonden[0].titel)

    def test_ongecontroleerd_en_in_orde_geven_niets(self):
        p = _p("canada")
        p.links = [{"tekst": "x", "url": "/a", "sectie": "", "status": None}, {"tekst": "y", "url": "/b", "sectie": "", "status": 200}]
        self.assertEqual(L.detecteer_links([p]), [])

    def test_vage_linktekst(self):
        p = _p("canada")
        p.links = [{"tekst": "hier", "url": "/a", "sectie": "", "status": 200}]
        self.assertEqual(len(_met(L.detecteer_links([p]), "Linktekst")), 1)

    def test_controle_gebruikt_sitemap_en_cache(self):
        p = _p("canada")
        p.links = [
            {"tekst": "a", "url": "/legaliseren/apostille", "sectie": "", "status": None},
            {"tekst": "b", "url": "https://extern.example/x", "sectie": "", "status": None},
            {"tekst": "c", "url": "mailto:a@b.nl", "sectie": "", "status": None},
        ]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(linkcontrole, "controleer_url", return_value=404) as vraag:
            cache = pathlib.Path(tmp) / "links.json"
            linkcontrole.controleer_links([p], ["https://www.nederlandwereldwijd.nl/legaliseren/apostille"], cache_pad=cache, pauze=False)
            self.assertEqual([l["status"] for l in p.links], [200, 404, None])
            vraag.assert_called_once_with("https://extern.example/x")
            linkcontrole.controleer_links([p], [], cache_pad=cache, pauze=False)
            self.assertEqual(vraag.call_count, 2)  # alleen de interne link is nu nieuw

    def test_blokkade_door_de_omgeving_wordt_niet_onthouden(self):
        p = _p("canada")
        p.links = [{"tekst": "a", "url": "https://extern.example/x", "sectie": "", "status": None}]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            linkcontrole, "controleer_url", return_value="fout: Tunnel connection failed: 403"
        ):
            cache = pathlib.Path(tmp) / "links.json"
            linkcontrole.controleer_links([p], [], cache_pad=cache, pauze=False)
            self.assertIsNone(p.links[0]["status"])
            self.assertEqual(json.loads(cache.read_text()), {})

    def test_dns_in_een_omgeving_zonder_internet_is_geen_fout(self):
        p = _p("canada")
        p.links = [{"tekst": "a", "url": "http://weg.example/x", "sectie": "", "status": None}]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            linkcontrole, "controleer_url", return_value="dns"
        ):
            linkcontrole.controleer_links([p], [], cache_pad=pathlib.Path(tmp) / "l.json", pauze=False)
        self.assertIsNone(p.links[0]["status"])


class TestTekst(unittest.TestCase):
    def test_schone_pagina_geeft_niets(self):
        self.assertEqual(L.detecteer_tekst([_p("duitsland")]), [])

    def test_spatiefouten_en_dubbel_woord(self):
        p = _p("duitsland", [
            ("U hoeft Duitse documenten niet te laten vertalen", "U hoeft  Duitse documenten niet te laten vertalen"),
            ("## Contact", "## Contact ?"),
        ])
        tekst = p.markdown.replace("Komt u er niet uit?", "Komt u er niet uit ?")
        titels = [b.titel for b in L.detecteer_tekst([hulp.legaliseren_pagina("duitsland", markdown=tekst)])]
        self.assertIn("Dubbele spatie", titels)
        self.assertIn("Spatie voor een leesteken", titels)

    def test_zin_met_kleine_letter_en_dubbel_woord(self):
        p = _p("duitsland", [("Na legalisatie", "Na legalisatie")])
        tekst = p.markdown.replace("## Contact", "Dit is een lange zinnen. dit begint klein. Het het is fout.\n\n## Contact")
        titels = [b.titel for b in L.detecteer_tekst([hulp.legaliseren_pagina("duitsland", markdown=tekst)])]
        self.assertIn("Zin begint met een kleine letter", titels)
        self.assertIn("Woord twee keer achter elkaar", titels)

    def test_eigennaam_twee_keer_is_geen_dubbel_woord(self):
        tekst = _p("duitsland").markdown.replace("## Contact", "Dit is in Pago Pago.\n\n## Contact")
        self.assertNotIn("Woord twee keer achter elkaar", [b.titel for b in L.detecteer_tekst([hulp.legaliseren_pagina("duitsland", markdown=tekst)])])

    def test_tikfout_tegen_de_norm_van_de_familie(self):
        basis = _p("duitsland")
        zusters = [_kopie(basis, f"land-{i}") for i in range(9)]
        fout = hulp.legaliseren_pagina("fout", markdown=basis.markdown.replace("documenten", "documneten", 1))
        gevonden = [b for b in L.detecteer_tekst(zusters + [fout]) if "tikfout" in b.titel]
        self.assertEqual(len(gevonden), 1)
        self.assertIn("documneten", gevonden[0].titel)
        self.assertEqual(gevonden[0].zekerheid, "laag")

    def test_afwijking_aan_het_woordeinde_is_geen_tikfout(self):
        # "legalisatei" is een tikfout, maar verschillen aan het eind zijn meestal een andere
        # vorm van een goed woord (aanvrager/aanvragen); die melden we bewust niet.
        basis = _p("duitsland")
        zusters = [_kopie(basis, f"land-{i}") for i in range(9)]
        fout = hulp.legaliseren_pagina("fout", markdown=basis.markdown.replace("legalisatie", "legalisatei", 1))
        self.assertEqual([b for b in L.detecteer_tekst(zusters + [fout]) if "tikfout" in b.titel], [])

    def test_woord_dat_op_een_pagina_staat_maar_niet_lijkt_op_een_gewoon_woord_is_goed(self):
        basis = _p("duitsland")
        zusters = [_kopie(basis, f"land-{i}") for i in range(9)]
        eigen = hulp.legaliseren_pagina("eigen", markdown=basis.markdown.replace("legalisatie", "legalisatie in Ulaanbaatar", 1))
        self.assertEqual([b for b in L.detecteer_tekst(zusters + [eigen]) if "tikfout" in b.titel], [])


class TestFamilie(unittest.TestCase):
    def test_de_familie_is_geconfigureerd_en_alle_detectoren_bestaan(self):
        import yaml

        families = {f["id"]: f for f in yaml.safe_load(pathlib.Path("regels/families.yaml").read_text())["families"]}
        f = families["legaliseren-landenpaginas"]
        self.assertEqual(f["formaat"], "markdown")
        self.assertTrue(set(f["detectoren"]) <= set(register.namen()))
        self.assertIn("landen-cdc", f["uitsluiten"])

    def test_alle_detectoren_draaien_samen_op_echte_pagina_s(self):
        paginas = [_p(l) for l in ("canada", "duitsland", "egypte", "japan", "cuba", "chili", "bahamas", "grenada", "heilige-stoel", "somalie")]
        gevonden, _ = register.draai(
            ["legaliseren_letop", "legaliseren_opbouw", "legaliseren_meer", "legaliseren_ambassade", "legaliseren_links", "legaliseren_tekst"],
            paginas, min_zusters=5, min_eensgezind=0.8, referentie=REFERENTIE,
        )
        self.assertTrue(gevonden)
        for b in gevonden:
            self.assertTrue(b.vingerafdruk)
            self.assertTrue(b.urls)

    def test_uitzonderingen_staan_in_de_regels(self):
        cfg = L.regels()
        self.assertEqual(set(cfg["afwijkende_opzet"]), {"heilige-stoel", "somalie", "rusland"})
        self.assertIn("cuba", cfg["bewuste_afwijkingen_ambassade"])
        self.assertIn("verenigde-arabische-emiraten", cfg["bewuste_afwijkingen_ambassade"])


if __name__ == "__main__":
    unittest.main()
