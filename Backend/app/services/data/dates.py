"""Shared conservative date inference for uploads and SQL result statistics."""
import pandas as pd


def infer_dates(series: pd.Series) -> pd.Series:
    # Pandas accepts bare ordinals ("1st", "2nd") as days in year 1.
    # Require calendar evidence before parsing, and never discard a category
    # merely because other cells happen to resemble dates.
    present = series.dropna()
    if present.empty:
        return series
    text = present.astype(str).str.strip()
    if not text.str.contains(r"(?:\b\d{4}\b|^\d{8}$|\d{1,2}[-/.]\d{1,2}[-/.]\d{2}\b)").all():
        return series
    if text.str.fullmatch(r"\d{4}").all():
        return series
    parsed = pd.to_datetime(series, errors="coerce", format="mixed")
    return parsed if parsed.notna().sum() == len(present) else series
