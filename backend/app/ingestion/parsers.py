"""Format parsers for every live watchlist source; each is pure (bytes -> list[dict]) so it can be unit-tested against saved fixtures with no network."""

from __future__ import annotations

import csv
import io
import json
import re
import xml.etree.ElementTree as ET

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
        # DOB / nationality are frequently embedded in the free-text Remarks, not a dedicated column.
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


def parse_ofsi_csv(raw: bytes) -> list[dict]:
    text = raw.decode("utf-8-sig", errors="replace")
    lines = text.splitlines()
    # First line may be a "Last Updated,<date>" banner rather than the header; drop it if present.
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
            "remarks": r.get("source"),           # names the originating sub-list (this feed aggregates several)
            "aliases": [a for a in (r.get("alt_names") or []) if a],
            "_source_override": r.get("source"),
        })
    return records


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


def _localname(tag: str) -> str:
    """Strip an XML namespace (`{uri}tag` -> `tag`); several of these feeds wrap
    their content in a default namespace that varies release to release."""
    return tag.rsplit("}", 1)[-1]


def _iter_local(root, *tag_candidates: str):
    """Yield every descendant element whose local tag matches any of `tag_candidates`,
    case-insensitively and namespace-agnostic."""
    wanted = {t.lower() for t in tag_candidates}
    for el in root.iter():
        if _localname(el.tag).lower() in wanted:
            yield el


def _xml_children(node, *tag_candidates: str) -> list:
    """Direct children of `node` matching any of `tag_candidates` (namespace-agnostic)."""
    wanted = {t.lower() for t in tag_candidates}
    return [c for c in node if _localname(c.tag).lower() in wanted]


def _xml_text(node, *tag_candidates: str) -> str | None:
    """Text of the first direct child matching any of `tag_candidates`."""
    for c in _xml_children(node, *tag_candidates):
        if c.text and c.text.strip():
            return c.text.strip()
    return None


def _xml_attr(node, *name_candidates: str) -> str | None:
    """First attribute on `node` whose (namespace-agnostic) name matches any candidate."""
    wanted = {n.lower() for n in name_candidates}
    for k, v in node.attrib.items():
        if _localname(k).lower() in wanted and v and v.strip():
            return v.strip()
    return None


def _pick(d: dict, *keys: str):
    """First present, non-empty value among `keys` in dict `d` (tolerates language/casing variants)."""
    for k in keys:
        v = d.get(k)
        if v not in (None, "", []):
            return v
    return None


def _reject_html_payload(raw: bytes) -> None:
    """Raise a clear error if a feed served an HTML page instead of its expected XML —
    a WAF interstitial, login wall, or "service unavailable" notice — so the recorded
    failure reads as an access problem rather than a cryptic XML-parser error."""
    head = raw[:2048].lower()
    if b"<!doctype html" in head or b"<html" in head:
        raise ValueError(
            "received an HTML page instead of XML — the host is most likely showing a "
            "maintenance/interstitial page rather than serving the feed"
        )


def parse_dfat_xlsx(raw: bytes) -> list[dict]:
    """Australia DFAT Consolidated List (.xlsx). Primary-name and AKA rows share a
    Reference, so rows are grouped by that reference before emitting one record per listing."""
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    try:
        ws = wb.active
        header: list[str] | None = None
        groups: dict[str, dict] = {}
        order: list[str] = []
        for row in ws.iter_rows(values_only=True):
            cells = ["" if c is None else str(c).strip() for c in row]
            if not any(cells):
                continue
            lowered = [c.lower() for c in cells]
            if header is None:
                if any(h in lowered for h in ("name of individual or entity", "name", "reference")):
                    header = lowered
                continue
            r = {header[j]: (cells[j] if j < len(cells) else "") for j in range(len(header))}
            name = r.get("name of individual or entity") or r.get("name")
            if not name:
                continue
            ref = r.get("reference") or name[:24]
            name_type = (r.get("name type") or "").strip().lower()
            group = groups.get(ref)
            if group is None:
                group = {
                    "source_id": f"DFAT-{ref}",
                    "primary_name": name,
                    "entity_type": "entity" if "entit" in (r.get("type") or "").lower() else "individual",
                    "program": r.get("committee") or r.get("listing information") or None,
                    "listing_ref": ref,
                    "nationality": r.get("citizenship") or r.get("nationality") or None,
                    "date_of_birth": r.get("date of birth") or r.get("dob") or None,
                    "remarks": r.get("additional information") or None,
                    "aliases": [],
                }
                groups[ref] = group
                order.append(ref)
            elif name != group["primary_name"] and name not in group["aliases"]:
                # Any subsequent row sharing the reference is an AKA, unless explicitly primary.
                if name_type in ("", "primary name", "primary") and not group["primary_name"]:
                    group["primary_name"] = name
                else:
                    group["aliases"].append(name)
        return [groups[ref] for ref in order]
    finally:
        wb.close()


def parse_sema_xml(raw: bytes) -> list[dict]:
    """Canada Special Economic Measures Act (SEMA) consolidated list (.xml)."""
    _reject_html_payload(raw)
    records = []
    root = ET.fromstring(raw)
    for i, node in enumerate(_iter_local(root, "Record", "Item")):
        given = _xml_text(node, "GivenName", "FirstName")
        last = _xml_text(node, "LastName_Entity", "LastName", "Entity", "Name")
        name = " ".join(p for p in (given, last) if p) or last or given
        if not name:
            continue
        aliases: list[str] = []
        alias_blob = _xml_text(node, "Aliases", "AlsoKnownAs", "AKA")
        if alias_blob:
            aliases.extend(a.strip() for a in re.split(r"[;,]", alias_blob) if a.strip())
        for a_node in _xml_children(node, "Alias"):
            if a_node.text and a_node.text.strip():
                aliases.append(a_node.text.strip())
        ref = _xml_text(node, "Item", "Reference") or f"{i}"
        records.append({
            "source_id": f"SEMA-{ref}",
            "primary_name": name,
            "entity_type": "individual" if given else "entity",
            "program": _xml_text(node, "Schedule", "Program"),
            "listing_ref": ref,
            "nationality": _xml_text(node, "Country", "Nationality"),
            "date_of_birth": _xml_text(node, "DateOfBirth", "DOB"),
            "remarks": _xml_text(node, "Remarks", "Comments"),
            "aliases": [a for a in aliases if a != name],
        })
    return records


def parse_eu_xml(raw: bytes) -> list[dict]:
    """EU Consolidated Financial Sanctions List (.xml, FSD export schema): a `sanctionEntity`
    per listing, with one or more `nameAlias` elements (the `strong="true"` one is primary)."""
    _reject_html_payload(raw)
    records = []
    root = ET.fromstring(raw)
    for node in _iter_local(root, "sanctionEntity"):
        alias_nodes = _xml_children(node, "nameAlias")
        if not alias_nodes:
            continue
        primary = next((a for a in alias_nodes if _xml_attr(a, "strong") == "true"), alias_nodes[0])

        def _alias_name(a):
            return _xml_attr(a, "wholeName") or " ".join(
                p for p in (_xml_attr(a, "firstName"), _xml_attr(a, "lastName")) if p
            )

        name = _alias_name(primary)
        if not name:
            continue
        aliases = [n for a in alias_nodes if a is not primary and (n := _alias_name(a))]

        subject = next(iter(_xml_children(node, "subjectType")), None)
        code = (_xml_attr(subject, "classificationCode", "code") if subject is not None else None) or "P"
        entity_type = "individual" if code.upper().startswith("P") else "entity"

        birth = next(iter(_xml_children(node, "birthdate")), None)
        dob = _xml_attr(birth, "birthdate") if birth is not None else None

        citizenship = next(iter(_xml_children(node, "citizenship")), None)
        nat = _xml_attr(citizenship, "countryIso2Code", "countryDescription") if citizenship is not None else None

        reg = next(iter(_xml_children(node, "regulation")), None)
        program = _xml_attr(reg, "programme", "numberTitle") if reg is not None else None

        ref = _xml_attr(node, "euReferenceNumber", "logicalId") or name[:24]
        records.append({
            "source_id": f"EU-{ref}",
            "primary_name": name,
            "entity_type": entity_type,
            "program": program,
            "listing_ref": ref,
            "nationality": nat,
            "date_of_birth": dob,
            "remarks": _xml_text(node, "remark", "remarks"),
            "aliases": aliases,
        })
    return records


def parse_fr_json(raw: bytes) -> list[dict]:
    """France Trésor gels-avoirs consolidated publication (.json). Real schema is
    `Publications.PublicationDetail[]`, each a `Nature` ("Personne physique"/"Personne
    morale"/"Navire") plus a `RegistreDetail` array of {TypeChamp, Valeur[]} pairs rather
    than fixed columns — `Valeur` entries are grouped by TypeChamp before field lookup."""
    data = json.loads(raw)
    details = ((data.get("Publications") or {}).get("PublicationDetail") or []) if isinstance(data, dict) else []

    records = []
    for d in details:
        last_name = (d.get("Nom") or "").strip()
        if not last_name:
            continue
        nature = (d.get("Nature") or "").strip()
        is_individual = nature == "Personne physique"

        fields: dict[str, list[dict]] = {}
        for rd in d.get("RegistreDetail") or []:
            fields.setdefault(rd.get("TypeChamp"), []).extend(rd.get("Valeur") or [])

        given = fields["PRENOM"][0].get("Prenom") if fields.get("PRENOM") else None
        name = f"{given} {last_name}".strip() if (is_individual and given) else last_name

        aliases = [a.get("Alias") for a in fields.get("ALIAS", []) if a.get("Alias")]

        dob = None
        if fields.get("DATE_DE_NAISSANCE"):
            b = fields["DATE_DE_NAISSANCE"][0]
            annee, mois, jour = b.get("Annee"), b.get("Mois"), b.get("Jour")
            if annee and mois and jour:
                dob = f"{annee}-{str(mois).zfill(2)}-{str(jour).zfill(2)}"
            elif annee:
                dob = annee

        nat = None
        if fields.get("NATIONALITE"):
            nat = fields["NATIONALITE"][0].get("Pays")
        elif fields.get("ADRESSE_PM"):
            nat = fields["ADRESSE_PM"][0].get("Pays")

        program = None
        if fields.get("FONDEMENT_JURIDIQUE"):
            program = fields["FONDEMENT_JURIDIQUE"][0].get("FondementJuridiqueLabel")

        remarks = fields["MOTIFS"][0].get("Motifs") if fields.get("MOTIFS") else None

        ref = None
        if fields.get("REFERENCE_UE"):
            ref = fields["REFERENCE_UE"][0].get("ReferenceUe")
        elif fields.get("REFERENCE_ONU"):
            ref = fields["REFERENCE_ONU"][0].get("ReferenceOnu")
        ref = ref or d.get("IdRegistre")

        entity_type = "individual" if is_individual else ("vessel" if nature == "Navire" else "entity")
        records.append({
            "source_id": f"FR-{d.get('IdRegistre')}",
            "primary_name": name,
            "entity_type": entity_type,
            "program": program,
            "listing_ref": str(ref),
            "nationality": nat,
            "date_of_birth": dob,
            "remarks": remarks,
            "aliases": [a for a in aliases if a and a != name],
        })
    return records


_NZ_PROGRAM = "UN Security Council Resolutions 1267/1989/2253 & 1988 (NZ designation)"


def _nz_date(v) -> str | None:
    if v is None:
        return None
    if hasattr(v, "strftime"):
        return v.strftime("%Y-%m-%d")
    return _str(v)


def _parse_nz_sheet(ws, *, id_prefix: str, entity_type: str, name_fn, dob_col: str | None,
                     nat_col: str | None, remarks_col: str | None) -> list[dict]:
    """Group an Individuals/Organisations sheet's rows by their shared
    Sanctions_List_Permanent_Reference_Number — NZ publishes one row per name variant
    (primary + AKAs), all pointing at the same underlying UN listing."""
    header: list[str] | None = None
    groups: dict[str, dict] = {}
    order: list[str] = []
    for row in ws.iter_rows(values_only=True):
        if header is None:
            header = [(str(c).strip() if c is not None else "") for c in row]
            continue
        r = {header[j]: row[j] for j in range(min(len(header), len(row)))}
        ref = r.get("Sanctions_List_Permanent_Reference_Number")
        if not ref:
            continue
        ref = str(ref).strip()
        name = name_fn(r)
        if not name:
            continue
        group = groups.get(ref)
        if group is None:
            groups[ref] = group = {
                "source_id": f"{id_prefix}-{ref}",
                "primary_name": name,
                "entity_type": entity_type,
                "program": _NZ_PROGRAM,
                "listing_ref": ref,
                "nationality": _str(r.get(nat_col)) if nat_col else None,
                "date_of_birth": _nz_date(r.get(dob_col)) if dob_col else None,
                "remarks": _str(r.get(remarks_col)) if remarks_col else None,
                "aliases": [],
            }
            order.append(ref)
        elif name != group["primary_name"] and name not in group["aliases"]:
            group["aliases"].append(name)
    return [groups[ref] for ref in order]


def parse_nz_xlsx(raw: bytes) -> list[dict]:
    """New Zealand Police Designated Terrorist Entities list (.xlsx — replaced the
    legacy CSV export). Separate 'Individuals' and 'Organisations' sheets; each is
    grouped by reference via `_parse_nz_sheet`."""
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    try:
        records: list[dict] = []
        if "Individuals" in wb.sheetnames:
            records.extend(_parse_nz_sheet(
                wb["Individuals"], id_prefix="NZ-IND", entity_type="individual",
                name_fn=lambda r: " ".join(
                    str(p).strip() for p in
                    (r.get("LastName"), r.get("Name_1"), r.get("Name_2"), r.get("Name_3"), r.get("Name_4"))
                    if p not in (None, "")
                ) or None,
                dob_col="DOB_1", nat_col="Nationality_1", remarks_col="Other_2",
            ))
        if "Organisations" in wb.sheetnames:
            records.extend(_parse_nz_sheet(
                wb["Organisations"], id_prefix="NZ-ORG", entity_type="entity",
                name_fn=lambda r: _str(r.get("Name")),
                dob_col=None, nat_col=None, remarks_col="Other",
            ))
        return records
    finally:
        wb.close()


def parse_seco_xml(raw: bytes) -> list[dict]:
    """Switzerland SECO sanctions list (.xml)."""
    _reject_html_payload(raw)
    records = []
    root = ET.fromstring(raw)
    for i, node in enumerate(_iter_local(root, "target", "entry", "sanctions-entity")):
        name = _xml_text(node, "name", "whole-name", "official-name", "entity-name")
        if not name:
            continue
        type_raw = (_xml_attr(node, "type") or _xml_text(node, "type") or "").lower()
        entity_type = "entity" if ("legal" in type_raw or "entity" in type_raw) else "individual"
        aliases = []
        for a in _xml_children(node, "alias", "other-name"):
            an = (a.text.strip() if a.text else None) or _xml_attr(a, "name")
            if an and an != name:
                aliases.append(an)
        ref = _xml_attr(node, "ssid", "id") or _xml_text(node, "ssid", "id") or f"{i}"
        records.append({
            "source_id": f"SECO-{ref}",
            "primary_name": name,
            "entity_type": entity_type,
            "program": _xml_text(node, "sanctions-program", "program"),
            "listing_ref": ref,
            "nationality": _xml_text(node, "citizenship", "nationality"),
            "date_of_birth": _xml_text(node, "day-of-birth", "date-of-birth"),
            "remarks": _xml_text(node, "remark", "remarks", "comment"),
            "aliases": aliases,
        })
    return records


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
    "dfat_xlsx": parse_dfat_xlsx,
    "sema_xml": parse_sema_xml,
    "eu_xml": parse_eu_xml,
    "fr_json": parse_fr_json,
    "nz_xlsx": parse_nz_xlsx,
    "seco_xml": parse_seco_xml,
}
