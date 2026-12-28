"""Independent verifier for the research question using pandas on raw CSVs.

Imports NOTHING from clinical/. Must produce the same cohort count as the pipeline.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

try:
    import pandas as pd
except ImportError as exc:  # pragma: no cover
    raise SystemExit(
        "pandas is required to run tools/verify.py. Install it with: pip install pandas"
    ) from exc

# Independent list of metformin generic and brand/combo names (imports nothing from clinical).
METFORMIN_TERMS = (
    "metformin",
    "glucophage",
    "glumetza",
    "fortamet",
    "riomet",
    "janumet",
    "synjardy",
    "xigduo",
    "kombiglyze",
    "jentadueto",
    "invokamet",
    "kazano",
    "actoplus",
    "segluromet",
    "avandamet",
    "prandimet",
    "glucovance",
    "metaglip",
)
_METFORMIN_RE = re.compile("|".join(re.escape(t) for t in METFORMIN_TERMS), re.IGNORECASE)


def compute_research_count(data_dir: Path) -> dict[str, int]:
    patients = pd.read_csv(data_dir / "patients.csv", dtype=str, keep_default_na=False)
    conditions = pd.read_csv(data_dir / "conditions.csv", dtype=str, keep_default_na=False)
    meds = pd.read_csv(data_dir / "medications.csv", dtype=str, keep_default_na=False)
    obs = pd.read_csv(data_dir / "observations.csv", dtype=str, keep_default_na=False)

    # Known patients with valid birthdate.
    patients["birth_str"] = patients["BIRTHDATE"].str.slice(0, 10)
    patients["birth_dt"] = pd.to_datetime(patients["birth_str"], format="%Y-%m-%d", errors="coerce")
    patients = patients[patients["Id"].str.strip().ne("") & patients["birth_dt"].notna()].drop_duplicates("Id")
    birth_map = dict(zip(patients["Id"], patients["birth_dt"]))
    known_ids = set(birth_map.keys())

    # 1. Type 2 diabetes: SNOMED 44054006, any date.
    cond_valid = conditions[conditions["PATIENT"].isin(known_ids) & conditions["CODE"].eq("44054006")].copy()
    cond_valid["start_dt"] = pd.to_datetime(cond_valid["START"].str.slice(0, 10), format="%Y-%m-%d", errors="coerce")
    cond_valid = cond_valid[cond_valid["start_dt"].notna()]
    cond_valid["birth_dt"] = cond_valid["PATIENT"].map(birth_map)
    cond_valid = cond_valid[cond_valid["start_dt"] >= cond_valid["birth_dt"]]
    t2dm_ids = set(cond_valid["PATIENT"].unique())

    # 2. First metformin START date (calendar date as written) and age >= 18.
    met = meds[
        meds["PATIENT"].isin(known_ids)
        & meds["DESCRIPTION"].str.contains(_METFORMIN_RE, na=False)
    ].copy()
    met["start_dt"] = pd.to_datetime(met["START"].str.slice(0, 10), format="%Y-%m-%d", errors="coerce")
    met = met[met["start_dt"].notna()]
    met["birth_dt"] = met["PATIENT"].map(birth_map)
    met = met[met["start_dt"] >= met["birth_dt"]]
    first_met = met.groupby("PATIENT", as_index=False)["start_dt"].min()
    first_met["birth_dt"] = first_met["PATIENT"].map(birth_map)

    def age_years(row: pd.Series) -> int:
        b = row["birth_dt"]
        s = row["start_dt"]
        return (s.year - b.year) - ((s.month, s.day) < (b.month, b.day))

    first_met["age"] = first_met.apply(age_years, axis=1)
    adult_met = first_met[first_met["age"] >= 18].set_index("PATIENT")["start_dt"].to_dict()

    # 3. HbA1c (LOINC 4548-4) > 5.7% on a strictly later calendar day than first metformin date.
    hba1c = obs[obs["PATIENT"].isin(set(adult_met.keys())) & obs["CODE"].eq("4548-4")].copy()
    hba1c["obs_dt"] = pd.to_datetime(hba1c["DATE"].str.slice(0, 10), format="%Y-%m-%d", errors="coerce")
    hba1c["val_raw"] = pd.to_numeric(hba1c["VALUE"], errors="coerce")
    hba1c = hba1c[hba1c["obs_dt"].notna() & hba1c["val_raw"].notna()].copy()
    hba1c["val_pct"] = hba1c["val_raw"]
    is_mmol = hba1c["UNITS"].eq("mmol/mol")
    hba1c.loc[is_mmol, "val_pct"] = 0.09148 * hba1c.loc[is_mmol, "val_raw"] + 2.152
    hba1c = hba1c[hba1c["UNITS"].isin(["%", "mmol/mol"])]
    hba1c["first_met_dt"] = hba1c["PATIENT"].map(adult_met)
    hba1c_after = hba1c[(hba1c["obs_dt"] > hba1c["first_met_dt"]) & (hba1c["val_pct"] > 5.7)]
    hba1c_ids = set(hba1c_after["PATIENT"].unique())

    cohort = t2dm_ids & set(adult_met.keys()) & hba1c_ids
    return {
        "t2dm_patients": len(t2dm_ids),
        "adult_metformin_patients": len(adult_met),
        "t2dm_and_adult_metformin": len(t2dm_ids & set(adult_met.keys())),
        "research_count": len(cohort),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Independent pandas verifier for the research question.")
    parser.add_argument("--data", required=True, help="Path to CSV folder.")
    args = parser.parse_args()
    result = compute_research_count(Path(args.data))
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

