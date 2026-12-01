"""Conservative offline line extraction; preserve unsupported/missing item information."""

from datetime import datetime
import re

from beavers_choice.domain.models.quotations import QuotationError, RequestLine

UNITS = ("paper napkins", "table napkins", "paper plates", "paper cups", "poster boards",
         "invitation cards", "presentation folders", "sheets", "reams", "rolls", "packets",
         "cartons", "bundles", "packs", "units", "pieces", "flyers", "posters", "tickets",
         "balloons", "envelopes", "napkins", "cups", "plates", "notepads", "sheet", "ream",
         "roll", "packet", "carton", "bundle", "pack", "unit", "piece", "board", "flyer",
         "poster", "ticket", "balloon", "envelope", "napkin", "cup", "plate", "notepad")
UNIT_PATTERN = "|".join(re.escape(u) for u in UNITS)
COUNT = re.compile(r"(?<![\w.,-])(?P<qty>\d{1,3}(?:,\d{3})+|\d+)\s+(?P<unit>" + UNIT_PATTERN + r")\b", re.I)
ALIASES = {
    "a4 printer paper": "A4 paper", "a4 printing paper": "A4 paper",
    "standard printer paper": "Standard copy paper", "streamers": "Party streamers",
    "washi tape": "Decorative adhesive tape (washi tape)",
    "decorative washi tape": "Decorative adhesive tape (washi tape)",
    "table napkins": "Paper napkins",
}
PRODUCT_UNITS = {"Paper plates": "plate", "Paper cups": "cup", "Paper napkins": "napkin",
    "Disposable cups": "cup", "Table covers": "cover", "Envelopes": "envelope",
    "Sticky notes": "sheet", "Notepads": "pad", "Invitation cards": "card", "Flyers": "flyer",
    "Party streamers": "roll", "Decorative adhesive tape (washi tape)": "roll",
    "Paper party bags": "bag", "Name tags with lanyards": "tag", "Presentation folders": "folder",
    "Rolls of banner paper (36-inch width)": "roll"}
UNIT_ALIASES = {u: u[:-1] for u in UNITS if u.endswith("s")}
UNIT_ALIASES.update({"paper plates": "plate", "paper cups": "cup", "paper napkins": "napkin",
                     "table napkins": "napkin", "invitation cards": "card",
                     "presentation folders": "folder", "pieces": "unit", "piece": "unit",
                     "notepad": "pad", "notepads": "pad"})


def normalized(value):
    return re.sub(r"\s+", " ", value.casefold()).strip(" \t\r\n.,;:-")


def deadlines(text):
    text = text.replace("\\n", " ")
    pattern = r"\b(?:by|before)\s+([A-Za-z]+\s+\d{1,2}(?:st|nd|rd|th)?[,]?\s+\d{4}|\d{4}-\d{2}-\d{2})"
    result = set()
    for match in re.finditer(pattern, text, re.I):
        value = re.sub(r"(\d)(st|nd|rd|th)", r"\1", match[1], flags=re.I).replace(",", "")
        try:
            result.add(datetime.strptime(value, "%Y-%m-%d" if value[0].isdigit() else "%B %d %Y").date())
        except ValueError:
            continue
    return result


def _segments(text):
    text = text.replace("\\n", "\n")
    # Commas inside 10,000 are not list separators. Keep unquantified list items
    # rather than silently dropping them after a recognized item.
    split = r"\n+|;\s*|(?<!\d),\s*(?=\d|some\b|several\b)|\band\b(?=\s+(?:\d|some\b|several\b))"
    for part in re.split(split, text, flags=re.I):
        part = part.strip(" \t\r\n-*;")
        if part:
            yield part


def _description(value):
    value = re.sub(r"^\s*of\s+", "", value, flags=re.I)
    value = re.split(r"\b(?:for (?:our|the|an|a|my|upcoming)|delivered|by|before|"
                     r"please|thank|we need|we require|i need|the supplies|must be|"
                     r"with\s+(?:a\s+)?-?\d+(?:\.\d+)?\s*(?:%|percent)\s*(?:discount|off))\b",
                     value, maxsplit=1, flags=re.I)[0]
    value = re.split(r"\.(?:\s|$)", value, maxsplit=1)[0]
    return value.strip(" \t\r\n.,;-:")


def _resolve(line_id, description, unit, quantity, catalog):
    lookup = {normalized(row["item_name"]): row for row in catalog}
    label = normalized(description)
    exact = lookup.get(label) or lookup.get(normalized(ALIASES.get(label, "")))
    attributes = {}
    for key, pattern in [("size", r"\bA[0-9]\b|\b\d+(?:\.\d+)?[\"']?\s*[x×]\s*\d+(?:\.\d+)?"),
                         ("weight", r"\b\d+\s*(?:gsm|lb)\b"),
                         ("color", r"\b(?:white|assorted|various colors|biodegradable|colored|colourful|colorful)\b")]:
        values = re.findall(pattern, description, flags=re.I)
        if values:
            attributes[key] = "; ".join(values)
    candidate = exact
    if candidate is None:
        candidate = next((row for name, row in sorted(lookup.items(), key=lambda pair: -len(pair[0]))
                          if re.search(r"\b"+re.escape(name)+r"\b", label)), None)
    if candidate is None:
        for words, name in [(('glossy',), 'Glossy paper'), (('matte',), 'Matte paper'),
                            (('cardstock',), 'Cardstock'), (('construction', 'paper'), 'Construction paper'),
                            (('colored', 'paper'), 'Colored paper'), (('recycled', 'paper'), 'Recycled paper'),
                            (('a4', 'paper'), 'A4 paper'), (('envelopes',), 'Envelopes')]:
            if all(re.search(r"\b" + re.escape(word) + r"\b", label) for word in words):
                candidate = lookup.get(normalized(name)); break
    resolved = "RESOLVED"
    reason = "Exact catalog identity or reviewed alias; no pack conversion."
    units = None
    if quantity is None:
        resolved, reason = "NEEDS_CLARIFICATION", "A positive integer quantity is missing or invalid."
    elif candidate is None:
        resolved, reason = "UNSUPPORTED", "No supported exact catalog product or reviewed alias."
    elif exact is None:
        resolved, reason = "NEEDS_CLARIFICATION", "Requested size/color/grade or other qualifiers are not established by the catalog."
    else:
        expected_unit = "sheet" if candidate["category"] == "paper" else PRODUCT_UNITS.get(candidate["item_name"], "unit")
        actual_unit = UNIT_ALIASES.get(unit.casefold(), unit.casefold())
        if actual_unit != expected_unit:
            resolved, reason = "NEEDS_CLARIFICATION", f"Requested {unit} cannot be converted to catalog {expected_unit} without explicit pack evidence."
        else:
            units = quantity
    return RequestLine(line_id=line_id, raw_description=description or "Unspecified item", raw_unit=unit or "unspecified",
        requested_quantity=quantity, catalog_item=candidate["item_name"] if candidate else None,
        quantity_in_units=units if resolved == "RESOLVED" else None, resolution=resolved,
        attributes=attributes, evidence=reason)


def extract_lines(text, catalog):
    result = []
    for segment in _segments(text):
        matches = list(COUNT.finditer(segment))
        if not matches:
            if (re.search(r"\bfollowing\b.*[:.]?$", segment, re.I) or
                    re.match(r"^(?:dear|hello|hi)\b.*[,\:]$", segment, re.I) or
                    re.match(r"^(?:we |i |the supplies |please )?(?:need .*delivered|deliver|thank|please confirm|ensure delivery)", segment, re.I)):
                continue
            # Preserve an unquantified item rather than pretending it was absent.
            description = _description(segment)
            if description:
                result.append(_resolve(f"LINE-{len(result)+1}", description, "unspecified", None, catalog))
            continue
        for index, match in enumerate(matches):
            end = matches[index+1].start() if index+1 < len(matches) else len(segment)
            tail = _description(segment[match.end():end])
            unit = match["unit"]
            # Direct products such as '5,000 flyers' already contain their name.
            if unit.casefold() not in {"sheet", "sheets", "ream", "reams", "roll", "rolls", "packet", "packets",
                                      "pack", "packs", "carton", "cartons", "bundle", "bundles", "unit", "units", "piece", "pieces"}:
                description = unit + ((" " + tail) if tail else "")
            else:
                description = tail
            number = int(match["qty"].replace(",", ""))
            result.append(_resolve(f"LINE-{len(result)+1}", description, unit,
                                   number if 0 < number <= 10**9 else None, catalog))
    if not result:
        result.append(_resolve("LINE-1", text, "unspecified", None, catalog))
    if len(result) > 50:
        raise QuotationError("TOO_MANY_LINES")
    return tuple(result)
