"""
Format parsers for every live watchlist source.

Each parser takes the raw downloaded bytes and returns a list of canonical
record dicts with the keys consumed by `normalize_record`:

    source_id, primary_name, entity_type, program, listing_ref,
    nationality, date_of_birth, remarks, aliases (list[str])

Parsers are pure (bytes -> list[dict]) so they can be unit-tested against saved
fixtures with no network. Reachability of each source from a given host is a
separate concern handled by the ingestion orchestrator + link auditor.
"""

from __future__ import annotations

import csv
import io
import json
import re
import xml.etree.ElementTree as ET

# ---------------------------------------------------------------------------
# OFAC SDN / Consolidated (primary CSV, no header)
# Columns: ent_num, SDN_Name, SDN_Type, Program, Title, Call_Sign, Vess_type,
#          Tonnage, GRT, Vess_flag, Vess_owner, Remarks
# ---------------------------------------------------------------------------
_OFAC_TYPE = {"individual": "individual", "entity": "entity",
              "vessel": "vessel", "aircraft": "aircraft", "-0-": "individual"}


def parse_ofac_sdn(raw: bytes, *, id_prefix: str = "OFAC-SDN") -> list[dict]:
    records = []
    reader = csv.reader(io.StringIO(raw.decode("latin-1")))
    for row in reader:
        if len(row) < 4:
            continue
        name = (row[1] or "").strip().strip('"')
        if not name or name == "-0-":
            continue
        stype = (row[2] or "").strip().lower()
        remarks = row[11].strip() if len(row) > 11 and row[11] != "-0-" else None
        # DOB / nationality are frequently embedded in the free-text Remarks.
        dob = _extract(r"DOB\s+([0-9]{1,2}\s+\w+\s+[0-9]{4}|[0-9]{4})", remarks)
        nat = _extract(r"nationality\s+([A-Za-z ]+?)(?:;|$)", remarks)
        records.append({
            "source_id": f"{id_prefix}-{row[0]}",
            "primary_name": name,
            "entity_type": _OFAC_TYPE.get(stype, "individual"),
            "program": (row[3] or "").strip().strip('"') or None,
            "listing_ref": row[0],
            "nationality": nat,
            "date_of_birth": dob,
            "remarks": remarks,
            "aliases": [],
        })
    return records


def parse_ofac_cons(raw: bytes) -> list[dict]:
    return parse_ofac_sdn(raw, id_prefix="OFAC-CONS")


# ---------------------------------------------------------------------------
# UN Security Council consolidated list (XML)
# ---------------------------------------------------------------------------
def parse_un_xml(raw: bytes) -> list[dict]:
    records = []
    root = ET.fromstring(raw)

    def txt(node, tag):
        el = node.find(tag)
        return el.text.strip() if el is not None and el.text else None

    for kind, entity_type in (("INDIVIDUALS/INDIVIDUAL", "individual"),
                              ("ENTITIES/ENTITY", "entity")):
        for node in root.findall(kind):
            parts = [txt(node, f"{p}_NAME") for p in ("FIRST", "SECOND", "THIRD", "FOURTH")]
            name = " ".join(p for p in parts if p) if entity_type == "individual" else txt(node, "FIRST_NAME")
            if not name:
                continue
            aliases = []
            for al in node.findall("INDIVIDUAL_ALIAS") + node.findall("ENTITY_ALIAS"):
                an = txt(al, "ALIAS_NAME")
                if an:
                    aliases.append(an)
            nat = None
            nat_node = node.find("NATIONALITY")
            if nat_node is not None:
                nat = txt(nat_node, "VALUE")
            dob = None
            dob_node = node.find("INDIVIDUAL_DATE_OF_BIRTH")
            if dob_node is not None:
                dob = txt(dob_node, "DATE") or txt(dob_node, "YEAR")
            ref = txt(node, "REFERENCE_NUMBER") or txt(node, "DATAID")
            records.append({
                "source_id": f"UN-{txt(node, 'DATAID') or ref or name[:20]}",
                "primary_name": name,
                "entity_type": entity_type,
                "program": txt(node, "UN_LIST_TYPE"),
                "listing_ref": ref,
                "nationality": nat,
                "date_of_birth": dob,
                "remarks": txt(node, "COMMENTS1"),
                "aliases": aliases,
            })
    return records


# ---------------------------------------------------------------------------
# UK OFSI / UK Sanctions List (CSV). First line is "Last Updated,<date>";
# the second line is the header. Columns vary, so we parse by header name.
# ---------------------------------------------------------------------------
def parse_ofsi_csv(raw: bytes) -> list[dict]:
    text = raw.decode("utf-8-sig", errors="replace")
    lines = text.splitlines()
    # Drop the leading "Last Updated,..." banner line if present.
    if lines and lines[0].lower().startswith("last updated"):
        lines = lines[1:]
    reader = csv.DictReader(io.StringIO("\n".join(lines)))
    records = []
    for r in reader:
        r = {(k or "").strip(): (v or "").strip() for k, v in r.items()}
        name_parts = [r.get(f"Name {i}", "") for i in range(1, 7)]
        name = " ".join(p for p in name_parts if p and p != "0").strip()
        if not name:
            name = r.get("Name 6") or r.get("Full Name") or ""
        if not name:
            continue
        gid = r.get("Group ID") or r.get("Group Id") or r.get("UK Sanctions List Ref") or name[:24]
        records.append({
            "source_id": f"UKSL-{gid}",
            "primary_name": name,
            "entity_type": "entity" if "entity" in (r.get("Group Type", "").lower()) else "individual",
            "program": r.get("Regime") or r.get("Regime Name"),
            "listing_ref": r.get("UK Sanctions List Ref") or gid,
            "nationality": r.get("Nationality") or None,
            "date_of_birth": r.get("DOB") or None,
            "remarks": r.get("Other Information") or None,
            "aliases": [],
        })
    return records


# ---------------------------------------------------------------------------
# US Consolidated Screening List (JSON). Aggregates BIS Entity List, Denied
# Persons, Unverified List, plus re-exports of EU/UN/UK/OFAC entries. The
# `source` field on each result names the originating sub-list.
# ---------------------------------------------------------------------------
def parse_csl_json(raw: bytes) -> list[dict]:
    data = json.loads(raw)
    results = data.get("results", data if isinstance(data, list) else [])
    records = []
    for i, r in enumerate(results):
        name = r.get("name")
        if not name:
            continue
        ids = r.get("ids") or []
        ref = (ids[0].get("number") if ids and isinstance(ids[0], dict) else None) \
            or r.get("id") or f"{i}"
        records.append({
            "source_id": f"CSL-{r.get('source_list_url','')[-8:] or ''}-{r.get('id') or i}",
            "primary_name": name,
            "entity_type": "entity" if (r.get("type") or "").lower() in ("entity", "vessel") else "individual",
            "program": ", ".join(r.get("programs") or []) or r.get("source"),
            "listing_ref": ref,
            "nationality": (r.get("nationalities") or [None])[0],
            "date_of_birth": (r.get("dates_of_birth") or [None])[0],
            "remarks": r.get("source"),           # names the originating sub-list
            "aliases": [a for a in (r.get("alt_names") or []) if a],
            "_source_override": r.get("source"),  # e.g. "Entity List (EL) - ..."
        })
    return records


# ---------------------------------------------------------------------------
# FBI Most Wanted (JSON API)
# ---------------------------------------------------------------------------
def parse_fbi_json(raw: bytes) -> list[dict]:
    data = json.loads(raw)
    records = []
    for it in data.get("items", []):
        name = it.get("title")
        if not name:
            continue
        records.append({
            "source_id": f"FBI-{it.get('uid') or name[:24]}",
            "primary_name": name,
            "entity_type": "individual",
            "program": (it.get("subjects") or [None])[0],
            "listing_ref": it.get("uid"),
            "nationality": (it.get("nationality") or None),
            "date_of_birth": (it.get("dates_of_birth_used") or [None])[0],
            "remarks": _strip_html(it.get("description") or it.get("details")),
            "aliases": [a for a in (it.get("aliases") or []) if a],
        })
    return records


# ---------------------------------------------------------------------------
# UAE Local Terrorist List (Executive Regulation of Federal Law No. 7 of 2014).
# Consumed via OpenSanctions' machine-readable mirror of the official list
# (`ae_local_terrorists`), which publishes a stable "targets.simple.csv":
#   id, schema, name, aliases, birth_date, countries, addresses, identifiers, ...
# aliases and countries are ";"-separated.
# ---------------------------------------------------------------------------
def parse_opensanctions_simple(raw: bytes, *, id_prefix: str, program: str) -> list[dict]:
    records = []
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8")))
    for r in reader:
        name = (r.get("name") or "").strip()
        if not name:
            continue
        schema = (r.get("schema") or "").strip()
        entity_type = "individual" if schema == "Person" else "entity"
        aliases = [a.strip() for a in (r.get("aliases") or "").split(";") if a.strip()]
        countries = [c.strip().upper() for c in (r.get("countries") or "").split(";") if c.strip()]
        records.append({
            "source_id": f"{id_prefix}-{r.get('id') or name[:24]}",
            "primary_name": name,
            "entity_type": entity_type,
            "program": program,
            "listing_ref": r.get("id"),
            "nationality": countries[0] if countries else None,
            "date_of_birth": (r.get("birth_date") or None),
            "remarks": r.get("sanctions") or None,
            "aliases": aliases,
        })
    return records


def parse_uae_local(raw: bytes) -> list[dict]:
    return parse_opensanctions_simple(
        raw, id_prefix="UAE-LTL",
        program="UAE Local Terrorist List (Federal Law No. 7 of 2014)",
    )


# --- helpers ----------------------------------------------------------------
def _str(v) -> str | None:
    """Coerce a feed field to a stripped string; None/empty stay None."""
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def _extract(pattern: str, text: str | None) -> str | None:
    if not text:
        return None
    m = re.search(pattern, text, re.IGNORECASE)
    return m.group(1).strip() if m else None


def _strip_html(text: str | None) -> str | None:
    if not text:
        return None
    return re.sub(r"<[^>]+>", "", text).strip()[:500] or None


# Format key -> parser callable. The orchestrator looks a source's `fmt` up here.
REGISTRY = {
    "sdn_csv": parse_ofac_sdn,
    "cons_csv": parse_ofac_cons,
    "un_xml": parse_un_xml,
    "ofsi_csv": parse_ofsi_csv,
    "csl_json": parse_csl_json,
    "fbi_json": parse_fbi_json,
    "uae_local": parse_uae_local,
}
