"""
Standalone verification of the 6 newly-implemented watchlist format parsers
(dfat_xlsx, sema_xml, eu_xml, fr_json, nz_xlsx, seco_xml) against small
hand-built sample payloads — no network, no database.

Runs with no third-party dependencies beyond openpyxl (already a backend
requirement for batch-upload parsing):  python3 backend/tests/test_new_parsers.py
"""

import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.ingestion import parsers  # noqa: E402
from app.ingestion.parsers import REGISTRY  # noqa: E402

PASS, FAIL = 0, 0


def check(name, cond):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✓ {name}")
    else:
        FAIL += 1
        print(f"  ✗ {name}")


REQUIRED_FIELDS = {
    "source_id", "primary_name", "entity_type", "program",
    "listing_ref", "nationality", "date_of_birth", "remarks", "aliases",
}


def check_standard_shape(name, records):
    check(f"{name}: at least one record parsed", len(records) > 0)
    for r in records:
        missing = REQUIRED_FIELDS - r.keys()
        check(f"{name}: record has all standardized fields ({r.get('primary_name')})", not missing)


# ---------------------------------------------------------------------------
print("\n[1] Australia DFAT (dfat_xlsx)")
import openpyxl  # noqa: E402

wb = openpyxl.Workbook()
ws = wb.active
ws.append(["Reference", "Name of Individual or Entity", "Name Type", "Type",
           "Date of Birth", "Citizenship", "Committee", "Additional Information"])
ws.append(["AU-001", "Jane Suspect", "Primary Name", "Individual",
           "1980-01-01", "Ruritania", "Sanctions Committee", "Known financier"])
ws.append(["AU-001", "J. Suspect", "AKA", "Individual", "", "", "", ""])
ws.append(["AU-002", "Shady Holdings Ltd", "Primary Name", "Entity",
           "", "", "Sanctions Committee", "Front company"])
buf = io.BytesIO()
wb.save(buf)
dfat_raw = buf.getvalue()

dfat_records = parsers.parse_dfat_xlsx(dfat_raw)
check_standard_shape("dfat_xlsx", dfat_records)
check("dfat_xlsx: groups AKA row under the same reference", len(dfat_records) == 2)
jane = next(r for r in dfat_records if r["primary_name"] == "Jane Suspect")
check("dfat_xlsx: alias captured", "J. Suspect" in jane["aliases"])
check("dfat_xlsx: DOB captured", jane["date_of_birth"] == "1980-01-01")
check("dfat_xlsx: nationality captured", jane["nationality"] == "Ruritania")
shady = next(r for r in dfat_records if r["primary_name"] == "Shady Holdings Ltd")
check("dfat_xlsx: entity type detected", shady["entity_type"] == "entity")


# ---------------------------------------------------------------------------
print("\n[2] Canada SEMA (sema_xml)")
sema_raw = b"""<?xml version="1.0"?>
<SanctionsList>
  <Record>
    <GivenName>John</GivenName>
    <LastName_Entity>Doe</LastName_Entity>
    <Aliases>Johnny D; J. Doe</Aliases>
    <DateOfBirth>1975-05-05</DateOfBirth>
    <Country>Ruritania</Country>
    <Schedule>Schedule 1</Schedule>
    <Item>CA-100</Item>
    <Remarks>Sanctioned official</Remarks>
  </Record>
  <Record>
    <LastName_Entity>Rogue Corp</LastName_Entity>
    <Item>CA-101</Item>
    <Schedule>Schedule 2</Schedule>
  </Record>
</SanctionsList>"""

sema_records = parsers.parse_sema_xml(sema_raw)
check_standard_shape("sema_xml", sema_records)
check("sema_xml: two records parsed", len(sema_records) == 2)
john = next(r for r in sema_records if "John" in r["primary_name"])
check("sema_xml: individual detected", john["entity_type"] == "individual")
check("sema_xml: aliases split on delimiter", set(john["aliases"]) == {"Johnny D", "J. Doe"})
rogue = next(r for r in sema_records if r["primary_name"] == "Rogue Corp")
check("sema_xml: entity (no given name) detected", rogue["entity_type"] == "entity")


# ---------------------------------------------------------------------------
print("\n[3] EU Consolidated (eu_xml)")
eu_raw = b"""<?xml version="1.0"?>
<export xmlns="http://eu.fsd/schema">
  <sanctionEntity euReferenceNumber="EU.999">
    <subjectType classificationCode="P"/>
    <nameAlias firstName="Ivan" lastName="Rogov" wholeName="Ivan Rogov" strong="true"/>
    <nameAlias wholeName="Vanya Rogov" strong="false"/>
    <birthdate birthdate="1968-03-03" countryIso2Code="XX"/>
    <citizenship countryIso2Code="XX"/>
    <regulation programme="EU-SANC-2024" numberTitle="Council Regulation 2024/1"/>
    <remark>Designated for sanctions evasion</remark>
  </sanctionEntity>
  <sanctionEntity euReferenceNumber="EU.998">
    <subjectType classificationCode="E"/>
    <nameAlias wholeName="Umbrella Trading FZE" strong="true"/>
    <regulation programme="EU-SANC-2024"/>
  </sanctionEntity>
</export>"""

eu_records = parsers.parse_eu_xml(eu_raw)
check_standard_shape("eu_xml", eu_records)
check("eu_xml: two records parsed", len(eu_records) == 2)
ivan = next(r for r in eu_records if r["primary_name"] == "Ivan Rogov")
check("eu_xml: strong=true alias chosen as primary", ivan["primary_name"] == "Ivan Rogov")
check("eu_xml: other nameAlias captured as alias", "Vanya Rogov" in ivan["aliases"])
check("eu_xml: individual classification mapped", ivan["entity_type"] == "individual")
check("eu_xml: DOB from attribute", ivan["date_of_birth"] == "1968-03-03")
umbrella = next(r for r in eu_records if r["primary_name"] == "Umbrella Trading FZE")
check("eu_xml: entity classification mapped", umbrella["entity_type"] == "entity")


# ---------------------------------------------------------------------------
# NOTE: fr_json and nz_xlsx fixtures below mirror the REAL live schemas (verified
# against the actual gels-avoirs.dgtresor.gouv.fr JSON export and the actual NZ Police
# .xlsx export), not a guessed shape — both parsers were validated against a live
# download of each feed before this test file was written.
print("\n[4] France Trésor (fr_json)")
import json  # noqa: E402

fr_raw = json.dumps({
    "Publications": {
        "DatePublication": "2026-07-21T10:33:49+02:00",
        "PublicationDetail": [
            {
                "IdRegistre": 4240, "Nature": "Personne physique", "Nom": "EXEMPLE",
                "RegistreDetail": [
                    {"TypeChamp": "PRENOM", "Valeur": [{"Prenom": "Marie"}]},
                    {"TypeChamp": "ALIAS", "Valeur": [{"Alias": "M. Exemple", "Commentaire": ""},
                                                       {"Alias": "La Fantome", "Commentaire": ""}]},
                    {"TypeChamp": "DATE_DE_NAISSANCE", "Valeur": [{"Annee": "1990", "Mois": "2", "Jour": "2"}]},
                    {"TypeChamp": "NATIONALITE", "Valeur": [{"Pays": "RURITANIA"}]},
                    {"TypeChamp": "MOTIFS", "Valeur": [{"Motifs": "Financement du terrorisme"}]},
                    {"TypeChamp": "REFERENCE_UE", "Valeur": [{"ReferenceUe": "EU.1"}]},
                ],
            },
            {
                "IdRegistre": 7805, "Nature": "Personne morale", "Nom": "Societe Ecran SARL",
                "RegistreDetail": [
                    {"TypeChamp": "ADRESSE_PM", "Valeur": [{"Adresse": "1 Rue Fictive", "Pays": "RURITANIA"}]},
                    {"TypeChamp": "MOTIFS", "Valeur": [{"Motifs": "Contournement de sanctions"}]},
                ],
            },
        ],
    },
}).encode("utf-8")

fr_records = parsers.parse_fr_json(fr_raw)
check_standard_shape("fr_json", fr_records)
check("fr_json: two records parsed", len(fr_records) == 2)
marie = next(r for r in fr_records if r["primary_name"] == "Marie EXEMPLE")
check("fr_json: individual detected", marie["entity_type"] == "individual")
check("fr_json: aliases from grouped TypeChamp entries", set(marie["aliases"]) == {"M. Exemple", "La Fantome"})
check("fr_json: DOB assembled from Annee/Mois/Jour", marie["date_of_birth"] == "1990-02-02")
check("fr_json: nationality from NATIONALITE", marie["nationality"] == "RURITANIA")
check("fr_json: reason from MOTIFS", marie["remarks"] == "Financement du terrorisme")
societe = next(r for r in fr_records if r["primary_name"] == "Societe Ecran SARL")
check("fr_json: entity (Personne morale) detected", societe["entity_type"] == "entity")
check("fr_json: entity nationality falls back to ADRESSE_PM country", societe["nationality"] == "RURITANIA")


# ---------------------------------------------------------------------------
print("\n[5] New Zealand MFAT (nz_xlsx)")
import openpyxl as _openpyxl  # noqa: E402

nz_wb = _openpyxl.Workbook()
ind_ws = nz_wb.active
ind_ws.title = "Individuals"
ind_header = ["ID", "LastName", "Name_1", "Name_2", "Name_3", "Name_4", "Title",
              "DOB_1", "Nationality_1", "Other_2", "Sanctions_List_Permanent_Reference_Number"]
ind_ws.append(ind_header)
ind_ws.append([2, "SUSPICIOUS", "Ahmed", None, None, None, "Mr",
               "1985-06-06", "Ruritanian", "Known financier", "QDi.900"])
ind_ws.append([2.01, "SUSPICIOUS", "A.", None, None, None, None,
               None, None, None, "QDi.900"])
org_ws = nz_wb.create_sheet("Organisations")
org_ws.append(["ID", "Name", "Other", "Sanctions_List_Permanent_Reference_Number"])
org_ws.append([3, "Front Company Ltd", "Sanctions evasion vehicle", "QDe.900"])
nz_buf = io.BytesIO()
nz_wb.save(nz_buf)
nz_raw = nz_buf.getvalue()

nz_records = parsers.parse_nz_xlsx(nz_raw)
check_standard_shape("nz_xlsx", nz_records)
check("nz_xlsx: two records parsed (grouped by reference)", len(nz_records) == 2)
ahmed = next(r for r in nz_records if "Ahmed" in r["primary_name"])
check("nz_xlsx: individual detected", ahmed["entity_type"] == "individual")
check("nz_xlsx: AKA row folded into aliases", "SUSPICIOUS A." in ahmed["aliases"])
check("nz_xlsx: DOB from DOB_1", ahmed["date_of_birth"] == "1985-06-06")
check("nz_xlsx: nationality from Nationality_1", ahmed["nationality"] == "Ruritanian")
front = next(r for r in nz_records if r["primary_name"] == "Front Company Ltd")
check("nz_xlsx: entity (Organisations sheet) detected", front["entity_type"] == "entity")
check("nz_xlsx: entity remarks from Other column", front["remarks"] == "Sanctions evasion vehicle")


# ---------------------------------------------------------------------------
print("\n[6] Switzerland SECO (seco_xml)")
seco_raw = b"""<?xml version="1.0"?>
<sanctions-list>
  <target ssid="CH-1" type="natural-person">
    <name>Pyotr Testov</name>
    <alias>Peter Test</alias>
    <day-of-birth>1972-07-07</day-of-birth>
    <citizenship>Ruritania</citizenship>
    <sanctions-program>CH-SANC-1</sanctions-program>
    <remark>Asset freeze</remark>
  </target>
  <target ssid="CH-2" type="legal-entity">
    <name>Testov Holdings AG</name>
    <sanctions-program>CH-SANC-1</sanctions-program>
  </target>
</sanctions-list>"""

seco_records = parsers.parse_seco_xml(seco_raw)
check_standard_shape("seco_xml", seco_records)
check("seco_xml: two records parsed", len(seco_records) == 2)
pyotr = next(r for r in seco_records if r["primary_name"] == "Pyotr Testov")
check("seco_xml: individual detected", pyotr["entity_type"] == "individual")
check("seco_xml: alias captured", "Peter Test" in pyotr["aliases"])
holdings = next(r for r in seco_records if r["primary_name"] == "Testov Holdings AG")
check("seco_xml: legal-entity mapped to entity", holdings["entity_type"] == "entity")


# ---------------------------------------------------------------------------
# Real-world regression: SECO's own host has been observed returning an HTML
# "list currently unavailable" interstitial instead of the XML export. The XML
# parsers should fail with a clear, specific message rather than a cryptic
# ElementTree parse error several hundred bytes into a malformed document.
print("\n[7] HTML interstitial pages are rejected with a clear error, not a cryptic XML error")
html_page = (
    b'<?xml version="1.0" encoding="UTF-8"?>\n'
    b'<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN">\n'
    b'<html><body>The full XML list is currently unavailable. Please try again later.</body></html>'
)
for fmt_name, parser_fn in (("sema_xml", parsers.parse_sema_xml),
                            ("eu_xml", parsers.parse_eu_xml),
                            ("seco_xml", parsers.parse_seco_xml)):
    try:
        parser_fn(html_page)
        check(f"{fmt_name}: HTML payload raises", False)
    except ValueError as exc:
        check(f"{fmt_name}: HTML payload raises a clear, specific error", "HTML page" in str(exc))


# ---------------------------------------------------------------------------
print("\n[8] All 6 formats are registered in REGISTRY")
for fmt in ("dfat_xlsx", "sema_xml", "eu_xml", "fr_json", "nz_xlsx", "seco_xml"):
    check(f"REGISTRY has parser for {fmt}", fmt in REGISTRY and callable(REGISTRY[fmt]))

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
