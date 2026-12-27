"""Normalization layer for patients, conditions, medications, and observations.

Key rules:
- Calendar dates are strictly the first 10 chars as ISO YYYY-MM-DD (no TZ conversion).
- Exact raw-row duplicates are removed earlier in ingest; same (patient, day, code)
  rows with different values are all kept.
- Blank STOP means ongoing (None). Blank patient, code, or required date rejects.
- Unknown patient, unparseable/impossible required date, or date before birth rejects.
- STOP < START and event date > DEATHDATE are kept, flagged, and counted.
- Drugs map descriptions (including [brands], tall-man case, and / combinations)
  to lowercase generic ingredient tuples while keeping the RxNorm code.
- Explicit unit table normalizes tabled LOINCs (rejecting unknown units); untabled
  LOINCs are kept and multi-unit codes are reported.
- Implausible numeric values are flagged (never rejected).
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from typing import Dict, List, Optional, Tuple

from clinical.ingest import RejectEntry, StagedData

ISO_FULL_DATE_OR_TS_RE = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2})"
    r"(?:[T ](?P<hh>\d{2}):(?P<mm>\d{2}):(?P<ss>\d{2})(?:\.\d+)?(?P<tz>Z|[+-](?P<oh>\d{2}):(?P<om>\d{2}))?)?$"
)

# Canonical unit rules: loinc -> (canonical_unit, {accepted_unit: (scale, offset)})
CANONICAL_UNIT_RULES: Dict[str, Tuple[str, Dict[str, Tuple[float, float]]]] = {
    "4548-4": (
        "%",
        {
            "%": (1.0, 0.0),
            "mmol/mol": (0.09148, 2.152),
        },
    ),
    "10834-0": (
        "g/L",
        {
            "g/L": (1.0, 0.0),
            "g/dL": (10.0, 0.0),
        },
    ),
    "6768-6": ("U/L", {"U/L": (1.0, 0.0), "[iU]/L": (1.0, 0.0)}),
    "1742-6": ("U/L", {"U/L": (1.0, 0.0), "[iU]/L": (1.0, 0.0)}),
    "1920-8": ("U/L", {"U/L": (1.0, 0.0), "[iU]/L": (1.0, 0.0)}),
}

# Explicit plausible ranges in canonical units (flagged, never rejected). VERIFY with data.
PLAUSIBLE_RANGES: Dict[str, Tuple[float, float]] = {
    "4548-4": (3.5, 20.0),   # HbA1c (%) — note Synthea baseline has rows in (2, 3.5]
    "8480-6": (40.0, 300.0), # Systolic BP (mm[Hg])
    "8462-4": (20.0, 200.0), # Diastolic BP (mm[Hg])
    "8867-4": (20.0, 250.0), # Heart rate (/min)
    "39156-5": (10.0, 100.0),# BMI (kg/m2)
    "2339-0": (10.0, 1500.0),# Glucose (mg/dL)
    "2345-7": (10.0, 1500.0),# Glucose serum/plasma (mg/dL)
    "8310-5": (25.0, 45.0),  # Body temp (Cel)
    "9279-1": (4.0, 80.0),   # Respiratory rate (/min)
    "29463-7": (0.5, 500.0), # Body weight (kg)
    "8302-2": (25.0, 260.0), # Body height (cm)
}

# Explicit brand / pack -> generic ingredient tuple.
BRAND_TO_INGREDIENTS: Dict[str, Tuple[str, ...]] = {
    # Metformin single & combo brands (including common brands for unseen folders)
    "glucophage": ("metformin",),
    "glucophage xr": ("metformin",),
    "glumetza": ("metformin",),
    "fortamet": ("metformin",),
    "riomet": ("metformin",),
    "janumet": ("metformin", "sitagliptin"),
    "janumet xr": ("metformin", "sitagliptin"),
    "synjardy": ("empagliflozin", "metformin"),
    "synjardy xr": ("empagliflozin", "metformin"),
    "xigduo": ("dapagliflozin", "metformin"),
    "xigduo xr": ("dapagliflozin", "metformin"),
    "kombiglyze": ("metformin", "saxagliptin"),
    "kombiglyze xr": ("metformin", "saxagliptin"),
    "jentadueto": ("linagliptin", "metformin"),
    "invokamet": ("canagliflozin", "metformin"),
    "kazano": ("alogliptin", "metformin"),
    "actoplus": ("metformin", "pioglitazone"),
    "actoplus met": ("metformin", "pioglitazone"),
    "segluromet": ("ertugliflozin", "metformin"),
    "avandamet": ("metformin", "rosiglitazone"),
    "prandimet": ("metformin", "repaglinide"),
    "glucovance": ("glyburide", "metformin"),
    "metaglip": ("glipizide", "metformin"),
    # Brands seen in Coherent data catalog
    "verzenio": ("abemaciclib",),
    "yaz": ("drospirenone", "ethinyl estradiol"),
    "levora": ("ethinyl estradiol", "levonorgestrel"),
    "camila": ("norethindrone",),
    "seasonique": ("ethinyl estradiol", "levonorgestrel"),
    "ortho tri-cyclen": ("ethinyl estradiol", "norgestimate"),
    "norinyl": ("mestranol", "norethindrone"),
    "trinessa": ("ethinyl estradiol", "norgestimate"),
    "jolivette": ("norethindrone",),
    "errin": ("norethindrone",),
    "natazia": ("dienogest", "estradiol valerate"),
    "estrostep fe": ("ethinyl estradiol", "ferrous fumarate", "norethindrone"),
    "mirena": ("levonorgestrel",),
    "kyleena": ("levonorgestrel",),
    "liletta": ("levonorgestrel",),
    "nuvaring": ("ethinyl estradiol", "etonogestrel"),
    "pulmozyme": ("dornase alfa",),
}

KNOWN_INGREDIENTS: frozenset[str] = frozenset(
    {
        ing
        for ings in BRAND_TO_INGREDIENTS.values()
        for ing in ings
    }
    | {
        "abemaciclib", "acetaminophen", "albuterol", "alendronic acid", "alfentanil",
        "allopurinol", "alteplase", "amiodarone", "amlodipine", "amoxicillin",
        "ampicillin", "aspirin", "astemizole", "atomoxetine", "atorvastatin",
        "atropine", "canagliflozin", "captopril", "carbamazepine", "carbonate",
        "carvedilol", "cefaclor", "cefuroxime", "cetirizine", "chlorpheniramine",
        "cholecalciferol", "ciprofloxacin", "cisplatin", "clavulanate", "clonazepam",
        "clopidogrel", "colchicine", "cyclophosphamide", "cyclosporine", "desflurane",
        "dextromethorphan", "diazepam", "dienogest", "digoxin", "diphenhydramine",
        "docetaxel", "donepezil", "dornase alfa", "doxorubicin", "doxycycline",
        "doxylamine", "drospirenone", "duloxetine", "epinephrine", "epirubicin",
        "epoetin alfa", "estradiol valerate", "ethinyl estradiol", "etonogestrel",
        "etoposide", "exemestane", "fentanyl", "ferrous", "ferrous fumarate",
        "fexofenadine", "fluoxetine", "fluticasone propionate", "fulvestrant",
        "furosemide", "galantamine", "heparin", "hyaluronidase", "hydrochlorothiazide",
        "hydrocodone", "hydrocortisone", "ibuprofen", "insulin", "insulin lispro",
        "isoflurane", "letrozole", "leucovorin", "leuprolide", "levonorgestrel",
        "levothyroxine", "liraglutide", "lisinopril", "loratadine", "losartan",
        "medroxyprogesterone", "memantine", "meperidine", "mestranol", "metformin",
        "methotrexate", "methylphenidate", "midazolam", "milnacipran", "morphine",
        "naproxen", "neratinib", "nicotine", "nitrofurantoin", "nitroglycerin",
        "norelgestromin", "norethindrone", "norethynodrel", "norgestimate",
        "ondansetron", "oxaliplatin", "oxycodone", "paclitaxel", "palbociclib",
        "pancreatin", "penicillin g", "penicillin v", "phenazopyridine",
        "piperacillin", "prednisone", "pregabalin", "propofol", "remifentanil",
        "ribociclib", "rocuronium", "sacubitril", "salmeterol", "sertraline",
        "simvastatin", "sodium chloride", "sufentanil", "tacrine", "tamoxifen",
        "tazobactam", "terfenadine", "trastuzumab", "valsartan", "verapamil",
        "vitamin b 12", "vitamin k", "warfarin", "zoledronic acid",
    }
)

_BRACKET_RE = re.compile(r"\s*\[([^\]]+)\]\s*")
_PAREN_RE = re.compile(r"\(([^)]+)\)")
_COMBO_SPLIT_RE = re.compile(r"\s*/\s*(?=[A-Za-z])")
_NOISE_PREFIX_RE = re.compile(
    r"^(?:nda\d+\s+|abuse-deterrent\s+|\d+(?:\.\d+)?\s*(?:hr|ml|actuat)\s+)+",
    re.IGNORECASE,
)
_STRENGTH_RE = re.compile(
    r"\b\d+(?:\.\d+)?(?:/\d+(?:\.\d+)?)?\s*(?:mg|mcg|g|unt|ml|hr|actuat)(?:/(?:ml|hr|actuat))?\b",
    re.IGNORECASE,
)
_DOSAGE_FORM_RE = re.compile(
    r"\b(?:"
    r"extended release|delayed release|oral tablet|oral capsule|oral solution|"
    r"oral suspension|chewable tablet|injectable solution|injectable suspension|"
    r"injection|prefilled syringe|pen injector|auto-injector|topical cream|"
    r"transdermal system|transdermal patch|drug implant|intrauterine system|"
    r"metered dose inhaler|dry powder inhaler|inhalant solution|inhalation solution|"
    r"mucosal spray|vaginal ring|\d+\s*day\s*pack|per\s*\d+\s*hr"
    r")\b",
    re.IGNORECASE,
)
_SALT_RE = re.compile(
    r"\b(?:"
    r"hydrochloride|hydrocholoride|hydrobromide|hcl|sulfate|maleate|tartrate|"
    r"bitartrate|acetate|sodium|potassium|calcium|bromide|succinate|monohydrate|"
    r"macrocrystals|modified|isophane|human|porcine|regular|oysk"
    r")\b",
    re.IGNORECASE,
)
_CLEAN_ALPHA_RE = re.compile(r"[^a-z0-9\- ]+")
_WS_RE = re.compile(r"\s+")
_LEADING_NUM_RE = re.compile(r"^\d+(?:\.\d+)?\s+")


def parse_calendar_date(raw: str) -> Optional[date]:
    """Validate a full ISO date or timestamp and return its calendar date (no TZ conversion)."""
    if not raw:
        return None
    m = ISO_FULL_DATE_OR_TS_RE.match(raw)
    if m is None:
        return None
    if m.group("hh") is not None:
        hh = int(m.group("hh"))
        mm = int(m.group("mm"))
        ss = int(m.group("ss"))
        if not (0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59):
            return None
        if m.group("oh") is not None:
            oh = int(m.group("oh"))
            om = int(m.group("om"))
            if not (0 <= oh <= 23 and 0 <= om <= 59):
                return None
    try:
        return date.fromisoformat(m.group("date"))
    except ValueError:
        return None


def compute_age_years(birth: date, on_date: date) -> int:
    """Whole calendar-year age on `on_date` (Feb 29 births turn +1 on Mar 1)."""
    return (on_date.year - birth.year) - ((on_date.month, on_date.day) < (birth.month, birth.day))


def _clean_ingredient_token(part: str) -> str:
    s = part.strip().lower()
    s = _NOISE_PREFIX_RE.sub("", s)
    s = _STRENGTH_RE.sub(" ", s)
    s = _DOSAGE_FORM_RE.sub(" ", s)
    s_no_salt = _SALT_RE.sub(" ", s)
    if s_no_salt.strip() == "chloride" and "sodium" in s:
        s = "sodium chloride"
    else:
        s = s_no_salt
    # Remove trailing hyphenated salt/biologic suffix fragments left over (e.g. "hyaluronidase-")
    s = s.replace("-", " ")
    s = _LEADING_NUM_RE.sub("", s)
    s = _CLEAN_ALPHA_RE.sub(" ", s)
    s = _WS_RE.sub(" ", s).strip()
    return s


def normalize_drug_description(description: str) -> Tuple[Tuple[str, ...], bool]:
    """Map a medication DESCRIPTION to sorted lowercase generic ingredients and mapping status."""
    raw = (description or "").strip()
    if not raw:
        return (), False

    low = raw.lower()

    # Check brand-only or explicit pack names first (prefix match before numbers/day pack).
    for brand, ingredients in BRAND_TO_INGREDIENTS.items():
        if low == brand or low.startswith(brand + " "):
            return tuple(sorted(set(ingredients))), True

    # Handle bracketed brand names: check brand map, then strip brackets to keep generic text.
    brackets = _BRACKET_RE.findall(raw)
    stripped = _BRACKET_RE.sub(" ", raw).strip()

    # Handle parenthetical generic names like "Pulmozyme (Dornase Alfa)".
    parens = _PAREN_RE.findall(stripped)
    stripped_no_paren = _PAREN_RE.sub(" ", stripped).strip()

    # If the non-bracket text is empty or matches an explicit brand, resolve via brand.
    for br in brackets:
        br_low = br.strip().lower()
        if br_low in BRAND_TO_INGREDIENTS:
            return tuple(sorted(set(BRAND_TO_INGREDIENTS[br_low]))), True

    # Check if the base name (without parentheses) is empty/brand while parens have generic.
    if parens:
        base_low = stripped_no_paren.lower()
        if base_low in BRAND_TO_INGREDIENTS:
            return tuple(sorted(set(BRAND_TO_INGREDIENTS[base_low]))), True

    # Strip strengths (including MG/ML, UNT/ML, MG/HR, MG/ACTUAT) BEFORE splitting on "/".
    precleaned = _STRENGTH_RE.sub(" ", stripped_no_paren)
    combo_parts = _COMBO_SPLIT_RE.split(precleaned)
    ingredients: List[str] = []
    for part in combo_parts:
        tok = _clean_ingredient_token(part)
        if tok and any(ch.isalpha() for ch in tok):
            if tok == "insulin insulin":
                tok = "insulin"
            ingredients.append(tok)

    if not ingredients:
        if "metformin" in low:
            return ("metformin",), False
        return (), False

    result = tuple(sorted(set(ingredients)))
    is_mapped = all(tok in KNOWN_INGREDIENTS for tok in result)
    if "metformin" in low and "metformin" not in result:
        result = tuple(sorted(set(result) | {"metformin"}))
    return result, is_mapped


def normalize_unit_and_value(
    loinc: str, raw_unit: str, raw_value: str
) -> Tuple[str, Optional[float], Optional[str], Optional[str]]:
    """Return (canonical_unit, numeric_val, text_val, reject_reason).

    - Non-numeric text values are allowed (not errors) unless a non-canonical
      unit requires numeric conversion.
    - For LOINCs in CANONICAL_UNIT_RULES, unknown or blank units reject the row.
    """
    unit = (raw_unit or "").strip()
    val_str = (raw_value or "").strip()

    num_val: Optional[float] = None
    text_val: Optional[str] = None
    if val_str != "":
        try:
            parsed = float(val_str)
        except ValueError:
            text_val = val_str
        else:
            if not math.isfinite(parsed):
                return "", None, None, "NON_FINITE_VALUE"
            num_val = parsed

    if loinc in CANONICAL_UNIT_RULES:
        canonical_unit, allowed = CANONICAL_UNIT_RULES[loinc]
        allowed_lower = {k.lower(): v for k, v in allowed.items()}
        unit_key = unit.lower()
        if unit_key not in allowed_lower:
            return "", None, None, "UNKNOWN_UNIT"
        scale, offset = allowed_lower[unit_key]
        if num_val is not None:
            converted = scale * num_val + offset
            return canonical_unit, converted, None, None
        if unit_key != canonical_unit.lower():
            return "", None, None, "NON_NUMERIC_CONVERTIBLE_UNIT"
        return canonical_unit, None, text_val, None

    return unit, num_val, text_val, None


@dataclass
class PatientRecord:
    raw_id: str
    birth_date: date
    death_date: Optional[date]
    state: str
    gender: str
    race: str
    ethnicity: str
    marital: str


@dataclass
class ConditionRecord:
    raw_patient_id: str
    start_date: date
    stop_date: Optional[date]
    code: str
    description: str
    flag_stop_before_start: bool
    flag_after_death: bool


@dataclass
class MedicationRecord:
    raw_patient_id: str
    start_date: date
    stop_date: Optional[date]
    code: str
    description: str
    ingredients: Tuple[str, ...]
    flag_stop_before_start: bool
    flag_after_death: bool
    flag_unmapped_drug: bool


@dataclass
class ObservationRecord:
    raw_patient_id: str
    obs_date: date
    code: str
    description: str
    value_num: Optional[float]
    value_text: Optional[str]
    unit: str
    flag_after_death: bool
    flag_implausible: bool


@dataclass
class FileAccounting:
    rows_read: int
    kept: int
    rejected: int
    deduplicated: int
    rejected_by_reason: Dict[str, int] = field(default_factory=dict)
    flagged_by_reason: Dict[str, int] = field(default_factory=dict)

    def assert_balanced(self) -> None:
        assert self.rows_read == self.kept + self.rejected + self.deduplicated, (
            f"Row accounting mismatch: read={self.rows_read} "
            f"kept={self.kept} rejected={self.rejected} dedup={self.deduplicated}"
        )


@dataclass
class NormalizedData:
    patients: Dict[str, PatientRecord]
    conditions: List[ConditionRecord]
    medications: List[MedicationRecord]
    observations: List[ObservationRecord]
    rejects: List[RejectEntry]
    accounting: Dict[str, FileAccounting]
    unmapped_drug_descriptions: List[str]
    multi_unit_loinc_codes: Dict[str, Dict[str, int]]
    raw_identifiers: set[str]  # In-memory only for leak-scan tests; never persisted.
    # Precomputed BEFORE any date shift: (raw_patient_id, ingredient) -> (first_start, capped_age)
    first_drug_use: Dict[Tuple[str, str], Tuple[date, int]] = field(default_factory=dict)


def _col_map(header: List[str]) -> Dict[str, int]:
    return {name: i for i, name in enumerate(header)}


def _collect_raw_identifiers(header: List[str], row: Tuple[str, ...], idx: Dict[str, int]) -> List[str]:
    pii_cols = (
        "Id",
        "SSN",
        "DRIVERS",
        "PASSPORT",
        "FIRST",
        "LAST",
        "MAIDEN",
        "BIRTHPLACE",
        "ADDRESS",
        "CITY",
        "COUNTY",
        "ZIP",
        "LAT",
        "LON",
    )
    vals: List[str] = []
    for col in pii_cols:
        if col in idx:
            v = row[idx[col]].strip()
            if len(v) >= 2:
                vals.append(v)
    if "FIRST" in idx and "LAST" in idx:
        first = row[idx["FIRST"]].strip()
        last = row[idx["LAST"]].strip()
        if first and last:
            vals.append(f"{first} {last}")
    return vals


def normalize_staged(staged: StagedData) -> NormalizedData:
    """Normalize all four staged tables in memory with full reject/flag accounting."""
    rejects: List[RejectEntry] = list(staged.all_rejects())
    accounting: Dict[str, FileAccounting] = {}
    raw_identifiers: set[str] = set()

    # 1. Patients
    pt_raw = staged.tables["patients.csv"]
    p_idx = _col_map(pt_raw.header)
    patients: Dict[str, PatientRecord] = {}
    pt_rej_counts: Counter[str] = Counter(r.reason_code for r in pt_raw.rejects if r.reason_code != "EXACT_DUPLICATE")
    pt_norm_rejected = 0

    for line_no, row in pt_raw.rows:
        # Capture raw PII tokens in memory strictly for downstream leak scanning.
        raw_identifiers.update(_collect_raw_identifiers(pt_raw.header, row, p_idx))

        pid = row[p_idx["Id"]].strip()
        if not pid:
            pt_norm_rejected += 1
            pt_rej_counts["BLANK_PATIENT_ID"] += 1
            rejects.append(RejectEntry("patients.csv", line_no, "BLANK_PATIENT_ID"))
            continue
        if pid in patients:
            pt_norm_rejected += 1
            pt_rej_counts["DUPLICATE_PATIENT_ID"] += 1
            rejects.append(RejectEntry("patients.csv", line_no, "DUPLICATE_PATIENT_ID"))
            continue

        b_raw = row[p_idx["BIRTHDATE"]].strip()
        if not b_raw:
            pt_norm_rejected += 1
            pt_rej_counts["BLANK_REQUIRED_DATE"] += 1
            rejects.append(RejectEntry("patients.csv", line_no, "BLANK_REQUIRED_DATE"))
            continue
        b_dt = parse_calendar_date(b_raw)
        if b_dt is None:
            pt_norm_rejected += 1
            pt_rej_counts["INVALID_DATE"] += 1
            rejects.append(RejectEntry("patients.csv", line_no, "INVALID_DATE"))
            continue

        d_raw = row[p_idx["DEATHDATE"]].strip()
        d_dt: Optional[date] = None
        if d_raw:
            d_dt = parse_calendar_date(d_raw)
            if d_dt is None:
                pt_norm_rejected += 1
                pt_rej_counts["INVALID_DATE"] += 1
                rejects.append(RejectEntry("patients.csv", line_no, "INVALID_DATE"))
                continue
            if d_dt < b_dt:
                pt_norm_rejected += 1
                pt_rej_counts["DEATH_BEFORE_BIRTH"] += 1
                rejects.append(RejectEntry("patients.csv", line_no, "DEATH_BEFORE_BIRTH"))
                continue

        def opt_col(name: str) -> str:
            return row[p_idx[name]].strip() if name in p_idx else ""

        patients[pid] = PatientRecord(
            raw_id=pid,
            birth_date=b_dt,
            death_date=d_dt,
            state=opt_col("STATE"),
            gender=opt_col("GENDER"),
            race=opt_col("RACE"),
            ethnicity=opt_col("ETHNICITY"),
            marital=opt_col("MARITAL"),
        )

    pt_acc = FileAccounting(
        rows_read=pt_raw.rows_read,
        kept=len(patients),
        rejected=pt_raw.rejected_ingest + pt_norm_rejected,
        deduplicated=pt_raw.deduplicated,
        rejected_by_reason=dict(pt_rej_counts),
        flagged_by_reason={},
    )
    pt_acc.assert_balanced()
    accounting["patients.csv"] = pt_acc

    # 2. Conditions
    cond_raw = staged.tables["conditions.csv"]
    c_idx = _col_map(cond_raw.header)
    conditions: List[ConditionRecord] = []
    c_rej: Counter[str] = Counter(r.reason_code for r in cond_raw.rejects if r.reason_code != "EXACT_DUPLICATE")
    c_flags: Counter[str] = Counter()
    c_norm_rej = 0

    for line_no, row in cond_raw.rows:
        pid = row[c_idx["PATIENT"]].strip()
        if not pid:
            c_norm_rej += 1
            c_rej["BLANK_PATIENT_ID"] += 1
            rejects.append(RejectEntry("conditions.csv", line_no, "BLANK_PATIENT_ID"))
            continue
        pat = patients.get(pid)
        if pat is None:
            c_norm_rej += 1
            c_rej["UNKNOWN_PATIENT"] += 1
            rejects.append(RejectEntry("conditions.csv", line_no, "UNKNOWN_PATIENT"))
            continue
        code = row[c_idx["CODE"]].strip()
        if not code:
            c_norm_rej += 1
            c_rej["BLANK_CODE"] += 1
            rejects.append(RejectEntry("conditions.csv", line_no, "BLANK_CODE"))
            continue
        s_raw = row[c_idx["START"]].strip()
        if not s_raw:
            c_norm_rej += 1
            c_rej["BLANK_REQUIRED_DATE"] += 1
            rejects.append(RejectEntry("conditions.csv", line_no, "BLANK_REQUIRED_DATE"))
            continue
        s_dt = parse_calendar_date(s_raw)
        if s_dt is None:
            c_norm_rej += 1
            c_rej["INVALID_DATE"] += 1
            rejects.append(RejectEntry("conditions.csv", line_no, "INVALID_DATE"))
            continue
        if s_dt < pat.birth_date:
            c_norm_rej += 1
            c_rej["DATE_BEFORE_BIRTH"] += 1
            rejects.append(RejectEntry("conditions.csv", line_no, "DATE_BEFORE_BIRTH"))
            continue
        e_raw = row[c_idx["STOP"]].strip()
        e_dt: Optional[date] = None
        if e_raw:
            e_dt = parse_calendar_date(e_raw)
            if e_dt is None:
                c_norm_rej += 1
                c_rej["INVALID_STOP_DATE"] += 1
                rejects.append(RejectEntry("conditions.csv", line_no, "INVALID_STOP_DATE"))
                continue
        flag_sbs = bool(e_dt is not None and e_dt < s_dt)
        flag_ad = bool(pat.death_date is not None and s_dt > pat.death_date)
        if flag_sbs:
            c_flags["STOP_BEFORE_START"] += 1
        if flag_ad:
            c_flags["AFTER_DEATH"] += 1
        conditions.append(
            ConditionRecord(
                raw_patient_id=pid,
                start_date=s_dt,
                stop_date=e_dt,
                code=code,
                description=row[c_idx["DESCRIPTION"]].strip(),
                flag_stop_before_start=flag_sbs,
                flag_after_death=flag_ad,
            )
        )

    c_acc = FileAccounting(
        rows_read=cond_raw.rows_read,
        kept=len(conditions),
        rejected=cond_raw.rejected_ingest + c_norm_rej,
        deduplicated=cond_raw.deduplicated,
        rejected_by_reason=dict(c_rej),
        flagged_by_reason=dict(c_flags),
    )
    c_acc.assert_balanced()
    accounting["conditions.csv"] = c_acc

    # 3. Medications
    med_raw = staged.tables["medications.csv"]
    m_idx = _col_map(med_raw.header)
    medications: List[MedicationRecord] = []
    m_rej: Counter[str] = Counter(r.reason_code for r in med_raw.rejects if r.reason_code != "EXACT_DUPLICATE")
    m_flags: Counter[str] = Counter()
    m_norm_rej = 0
    drug_cache: Dict[str, Tuple[Tuple[str, ...], bool]] = {}
    unmapped_descs: set[str] = set()
    first_drug_use: Dict[Tuple[str, str], Tuple[date, int]] = {}

    for line_no, row in med_raw.rows:
        pid = row[m_idx["PATIENT"]].strip()
        if not pid:
            m_norm_rej += 1
            m_rej["BLANK_PATIENT_ID"] += 1
            rejects.append(RejectEntry("medications.csv", line_no, "BLANK_PATIENT_ID"))
            continue
        pat = patients.get(pid)
        if pat is None:
            m_norm_rej += 1
            m_rej["UNKNOWN_PATIENT"] += 1
            rejects.append(RejectEntry("medications.csv", line_no, "UNKNOWN_PATIENT"))
            continue
        code = row[m_idx["CODE"]].strip()
        if not code:
            m_norm_rej += 1
            m_rej["BLANK_CODE"] += 1
            rejects.append(RejectEntry("medications.csv", line_no, "BLANK_CODE"))
            continue
        s_raw = row[m_idx["START"]].strip()
        if not s_raw:
            m_norm_rej += 1
            m_rej["BLANK_REQUIRED_DATE"] += 1
            rejects.append(RejectEntry("medications.csv", line_no, "BLANK_REQUIRED_DATE"))
            continue
        s_dt = parse_calendar_date(s_raw)
        if s_dt is None:
            m_norm_rej += 1
            m_rej["INVALID_DATE"] += 1
            rejects.append(RejectEntry("medications.csv", line_no, "INVALID_DATE"))
            continue
        if s_dt < pat.birth_date:
            m_norm_rej += 1
            m_rej["DATE_BEFORE_BIRTH"] += 1
            rejects.append(RejectEntry("medications.csv", line_no, "DATE_BEFORE_BIRTH"))
            continue
        e_raw = row[m_idx["STOP"]].strip()
        e_dt = None
        if e_raw:
            e_dt = parse_calendar_date(e_raw)
            if e_dt is None:
                m_norm_rej += 1
                m_rej["INVALID_STOP_DATE"] += 1
                rejects.append(RejectEntry("medications.csv", line_no, "INVALID_STOP_DATE"))
                continue

        desc = row[m_idx["DESCRIPTION"]].strip()
        if desc in drug_cache:
            ingredients, is_mapped = drug_cache[desc]
        else:
            ingredients, is_mapped = normalize_drug_description(desc)
            drug_cache[desc] = (ingredients, is_mapped)
            if not is_mapped and desc:
                unmapped_descs.add(desc)

        flag_sbs = bool(e_dt is not None and e_dt < s_dt)
        flag_ad = bool(pat.death_date is not None and s_dt > pat.death_date)
        flag_unmapped = not is_mapped
        if flag_sbs:
            m_flags["STOP_BEFORE_START"] += 1
        if flag_ad:
            m_flags["AFTER_DEATH"] += 1
        if flag_unmapped:
            m_flags["UNMAPPED_DRUG"] += 1

        medications.append(
            MedicationRecord(
                raw_patient_id=pid,
                start_date=s_dt,
                stop_date=e_dt,
                code=code,
                description=desc,
                ingredients=ingredients,
                flag_stop_before_start=flag_sbs,
                flag_after_death=flag_ad,
                flag_unmapped_drug=flag_unmapped,
            )
        )

        # Precompute earliest start & capped age (90+) BEFORE any date shifting.
        for ing in ingredients:
            key = (pid, ing)
            prev = first_drug_use.get(key)
            if prev is None or s_dt < prev[0]:
                raw_age = compute_age_years(pat.birth_date, s_dt)
                capped_age = min(raw_age, 90)
                first_drug_use[key] = (s_dt, capped_age)

    m_acc = FileAccounting(
        rows_read=med_raw.rows_read,
        kept=len(medications),
        rejected=med_raw.rejected_ingest + m_norm_rej,
        deduplicated=med_raw.deduplicated,
        rejected_by_reason=dict(m_rej),
        flagged_by_reason=dict(m_flags),
    )
    m_acc.assert_balanced()
    accounting["medications.csv"] = m_acc

    # 4. Observations
    obs_raw = staged.tables["observations.csv"]
    o_idx = _col_map(obs_raw.header)
    observations: List[ObservationRecord] = []
    o_rej: Counter[str] = Counter(r.reason_code for r in obs_raw.rejects if r.reason_code != "EXACT_DUPLICATE")
    o_flags: Counter[str] = Counter()
    o_norm_rej = 0
    loinc_unit_counts: Dict[str, Counter[str]] = defaultdict(Counter)

    for line_no, row in obs_raw.rows:
        pid = row[o_idx["PATIENT"]].strip()
        if not pid:
            o_norm_rej += 1
            o_rej["BLANK_PATIENT_ID"] += 1
            rejects.append(RejectEntry("observations.csv", line_no, "BLANK_PATIENT_ID"))
            continue
        pat = patients.get(pid)
        if pat is None:
            o_norm_rej += 1
            o_rej["UNKNOWN_PATIENT"] += 1
            rejects.append(RejectEntry("observations.csv", line_no, "UNKNOWN_PATIENT"))
            continue
        code = row[o_idx["CODE"]].strip()
        if not code:
            o_norm_rej += 1
            o_rej["BLANK_CODE"] += 1
            rejects.append(RejectEntry("observations.csv", line_no, "BLANK_CODE"))
            continue
        d_raw = row[o_idx["DATE"]].strip()
        if not d_raw:
            o_norm_rej += 1
            o_rej["BLANK_REQUIRED_DATE"] += 1
            rejects.append(RejectEntry("observations.csv", line_no, "BLANK_REQUIRED_DATE"))
            continue
        o_dt = parse_calendar_date(d_raw)
        if o_dt is None:
            o_norm_rej += 1
            o_rej["INVALID_DATE"] += 1
            rejects.append(RejectEntry("observations.csv", line_no, "INVALID_DATE"))
            continue
        if o_dt < pat.birth_date:
            o_norm_rej += 1
            o_rej["DATE_BEFORE_BIRTH"] += 1
            rejects.append(RejectEntry("observations.csv", line_no, "DATE_BEFORE_BIRTH"))
            continue

        unit, val_num, val_text, unit_err = normalize_unit_and_value(
            code, row[o_idx["UNITS"]], row[o_idx["VALUE"]]
        )
        if unit_err is not None:
            o_norm_rej += 1
            o_rej[unit_err] += 1
            rejects.append(RejectEntry("observations.csv", line_no, unit_err))
            continue

        if unit:
            loinc_unit_counts[code][unit] += 1

        flag_ad = bool(pat.death_date is not None and o_dt > pat.death_date)
        flag_imp = False
        if val_num is not None and code in PLAUSIBLE_RANGES:
            lo, hi = PLAUSIBLE_RANGES[code]
            if val_num < lo or val_num > hi:
                flag_imp = True

        if flag_ad:
            o_flags["AFTER_DEATH"] += 1
        if flag_imp:
            o_flags["IMPLAUSIBLE_VALUE"] += 1

        observations.append(
            ObservationRecord(
                raw_patient_id=pid,
                obs_date=o_dt,
                code=code,
                description=row[o_idx["DESCRIPTION"]].strip(),
                value_num=val_num,
                value_text=val_text,
                unit=unit,
                flag_after_death=flag_ad,
                flag_implausible=flag_imp,
            )
        )

    multi_unit_loinc_codes = {
        code: dict(units)
        for code, units in sorted(loinc_unit_counts.items())
        if len(units) > 1
    }

    o_acc = FileAccounting(
        rows_read=obs_raw.rows_read,
        kept=len(observations),
        rejected=obs_raw.rejected_ingest + o_norm_rej,
        deduplicated=obs_raw.deduplicated,
        rejected_by_reason=dict(o_rej),
        flagged_by_reason=dict(o_flags),
    )
    o_acc.assert_balanced()
    accounting["observations.csv"] = o_acc

    return NormalizedData(
        patients=patients,
        conditions=conditions,
        medications=medications,
        observations=observations,
        rejects=rejects,
        accounting=accounting,
        unmapped_drug_descriptions=sorted(unmapped_descs),
        multi_unit_loinc_codes=multi_unit_loinc_codes,
        raw_identifiers=raw_identifiers,
        first_drug_use=first_drug_use,
    )
