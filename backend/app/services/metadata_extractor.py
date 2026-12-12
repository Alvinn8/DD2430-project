from __future__ import annotations

import io
import csv
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import pandas as pd

NUM = r"(-?\d+(?:[.,]\d+)?(?:[eE][-+]?\d+)?)"
PREFIX = r"^[#;/\s]*"
SEP = r"\s*[:=\t;,]\s*"

HEADER_PATTERNS: dict[str, re.Pattern[str]] = {
    "sample_name": re.compile(
        PREFIX + r"(?:sample(?:\s*name|\s*id)?|identity|specimen)" + SEP + r"(.+)$",
        re.I,
    ),
    "sample_mass": re.compile(
        PREFIX
        + r"(?:sample\s*)?(?:mass|weight|wt\.?|size)"
        + SEP
        + NUM
        + r"\s*(mg|µg|μg|ug|g)?\b",
        re.I,
    ),
    "heating_rate": re.compile(
        PREFIX
        + r"(?:heating\s*rate|scan\s*rate|ramp(?:\s*rate)?|rate|slope)"
        + SEP
        + NUM
        + r"\s*([°º]?\s*[CK]\s*/\s*(?:min|s|h))?",
        re.I,
    ),
    "crucible": re.compile(
        PREFIX + r"(?:pan|crucible|pan\s*type)" + SEP + r"(.+)$", re.I
    ),
    "purge_gas": re.compile(
        PREFIX + r"(?:purge\s*)?gas(?:\s*1)?" + SEP + r"([A-Za-z][A-Za-z0-9]*)"
        r"(?:.*?" + NUM + r"\s*(ml/min|cm3/min|l/min))?",
        re.I,
    ),
    "endotherm_dir": re.compile(
        r"endo(?:therm(?:ic)?)?\s*(?:peaks?|direction|heat\s*flow)?\s*(?:point\s*|is\s*|:\s*|=\s*)?"
        r"(up(?:ward)?|down(?:ward)?)",
        re.I,
    ),
    "exo_direction": re.compile(
        r"exo(?:therm(?:ic)?)?\s*(?:peaks?|direction|heat\s*flow)?\s*(?:point\s*|is\s*|:\s*|=\s*)?"
        r"(up(?:ward)?|down(?:ward)?)",
        re.I,
    ),
    "temp_range": re.compile(
        PREFIX
        + r"(?:temperature\s*)?(?:range|program)\b.*?"
        + NUM
        + r"\s*(?:to|-|–|…|\.\.)\s*"
        + NUM
        + r"\s*([°º]?\s*[CKF])?",
        re.I,
    ),
}
METHOD_HEATING_RATE = re.compile(
    r"\bramp\b\s*" + NUM + r"\s*([°º]?\s*[CK]\s*/\s*(?:min|s|h))",
    re.I,
)


def _decode_text(raw_bytes: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-16", "cp1252"):
        try:
            return raw_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("utf-8", errors="replace")


def _dec(value: str | None) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(value.replace(",", "."))
    except InvalidOperation:
        return None


def _temperature_c(value: Decimal, unit: str) -> Decimal:
    normalized = unit.replace("°", "").replace("º", "").strip().upper()
    if normalized == "K":
        return value - Decimal("273.15")
    if normalized == "F":
        return (value - Decimal(32)) * Decimal(5) / Decimal(9)
    if normalized == "C":
        return value
    raise ValueError(f"Unsupported temperature unit: {unit}")


def _column_kind(column: str) -> str | None:
    name = re.sub(r"[^a-z]", "", column.lower())
    if "temperature" in name or name.startswith("temp"):
        return "temperature"
    if "heatflow" in name or "heatflux" in name:
        return "heat_flow"
    if "time" in name:
        return "time"
    return None


def _column_unit(  # pylint: disable=too-many-return-statements
    column: str, kind: str
) -> str:
    normalized = column.lower().replace("μ", "µ")
    units = re.findall(r"[a-zµ]+", normalized)

    if kind == "temperature":
        units = [unit for unit in units if unit not in ("temperature", "temp")]
        token = units[-1] if units else ""
        if token in ("k", "kelvin"):
            return "K"
        if token in ("f", "fahrenheit"):
            return "F"
        if token in ("c", "celsius", "degc"):
            return "C"
        if token:
            raise ValueError(f"Unsupported temperature unit in column '{column}'")
        raise ValueError(f"Temperature unit is missing from column '{column}'")

    if kind == "heat_flow":
        units = [unit for unit in units if unit not in ("heat", "flow", "heatflow", "heatflux")]
        token = units[-1] if units else ""
        if re.search(r"/\s*(?:mg|g)\b", normalized):
            raise ValueError(
                f"Mass-normalized heat flow in '{column}' cannot be converted to mW "
                "without sample mass"
            )
        flow_units = {"w": "W", "mw": "mW", "uw": "uW", "µw": "uW"}
        if token in flow_units:
            return flow_units[token]
        if token:
            raise ValueError(f"Unsupported heat-flow unit in column '{column}'")
        raise ValueError(f"Heat-flow unit is missing from column '{column}'")

    if kind == "time":
        units = [unit for unit in units if unit not in ("time", "elapsed")]
        token = units[-1] if units else ""
        time_units = {
            "s": "s",
            "sec": "s",
            "secs": "s",
            "second": "s",
            "seconds": "s",
            "ms": "ms",
            "millisecond": "ms",
            "milliseconds": "ms",
            "min": "min",
            "mins": "min",
            "minute": "min",
            "minutes": "min",
            "h": "h",
            "hr": "h",
            "hrs": "h",
            "hour": "h",
            "hours": "h",
        }
        if token in time_units:
            return time_units[token]
        if token:
            raise ValueError(f"Unsupported time unit in column '{column}'")
        raise ValueError(f"Time unit is missing from column '{column}'")

    raise ValueError(f"Unsupported measurement kind: {kind}")


def _convert_column(values: pd.Series, kind: str, unit: str) -> pd.Series:
    numeric = pd.to_numeric(values, errors="coerce")
    if kind == "temperature":
        if unit == "K":
            return numeric - 273.15
        if unit == "F":
            return (numeric - 32) * (5 / 9)
        return numeric
    if kind == "heat_flow":
        return numeric * {"W": 1000, "mW": 1, "uW": 0.001}[unit]
    return numeric * {"s": 1, "ms": 0.001, "min": 60, "h": 3600}[unit]


def normalize_dsc_table(table: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Convert DSC columns to seconds, Celsius, and milliwatts."""
    columns: dict[str, str] = {}
    source_units: dict[str, str] = {}
    for column in table.columns:
        kind = _column_kind(str(column))
        if kind is None:
            continue
        if kind in columns:
            raise ValueError(f"Multiple {kind.replace('_', ' ')} columns were found")
        columns[kind] = str(column)
        source_units[kind] = _column_unit(str(column), kind)

    for required in ("temperature", "heat_flow"):
        if required not in columns:
            raise ValueError(f"DSC data is missing a {required.replace('_', ' ')} column")

    normalized = pd.DataFrame(index=table.index)
    if "time" in columns:
        normalized["time_s"] = _convert_column(
            table[columns["time"]], "time", source_units["time"]
        )
    else:
        normalized["time_s"] = float("nan")
    normalized["temperature_C"] = _convert_column(
        table[columns["temperature"]], "temperature", source_units["temperature"]
    )
    normalized["heat_flow_mW"] = _convert_column(
        table[columns["heat_flow"]], "heat_flow", source_units["heat_flow"]
    )

    if normalized["temperature_C"].notna().sum() == 0:
        raise ValueError("DSC data has no numeric temperature values")
    if normalized["heat_flow_mW"].notna().sum() == 0:
        raise ValueError("DSC data has no numeric heat-flow values")

    units = {
        "temperature_unit": "C",
        "heat_flow_unit": "mW",
        "time_unit": "s",
        "has_time_axis": bool(normalized["time_s"].notna().any()),
        "is_mass_normalized": False,
    }
    return normalized.reset_index(drop=True), units


def _read_ta_export(  # pylint: disable=too-many-branches
    lines: list[str], start_index: int, filename: str
) -> pd.DataFrame:
    signal_columns: dict[int, str] = {}
    for line in lines[:start_index]:
        try:
            fields = next(csv.reader([line], delimiter="\t"))
        except csv.Error:
            continue
        if len(fields) > 1 and (match := re.fullmatch(r"\s*Sig(\d+)\s*", fields[0], re.I)):
            signal_columns[int(match.group(1))] = "\t".join(fields[1:]).strip()

    columns = [signal_columns[index] for index in sorted(signal_columns)]
    kinds = {_column_kind(column) for column in columns}
    if "temperature" not in kinds or "heat_flow" not in kinds:
        raise ValueError(f"Missing Sig column descriptions in '{filename}'")

    data_rows: list[list[float]] = []
    delimiter: str | None = None
    for line in lines[start_index + 1 :]:
        if not line.strip():
            continue
        if delimiter is None:
            delimiter = "\t" if "\t" in line else "whitespace"
        cells = (
            [cell.strip() for cell in line.rstrip("\r\n").split("\t")]
            if delimiter == "\t"
            else re.split(r"\s+", line.strip())
        )
        while len(cells) > len(columns) and not cells[-1]:
            cells.pop()
        if len(cells) != len(columns):
            if data_rows:
                break
            raise ValueError(f"Invalid data row after StartOfData in '{filename}'")

        try:
            row = [
                float(cell.replace(",", ".").replace("−", "-")) if cell else float("nan")
                for cell in cells
            ]
        except ValueError:
            if data_rows:
                break
            raise ValueError(f"No numeric data rows after StartOfData in '{filename}'")
        data_rows.append(row)

    if not data_rows:
        raise ValueError(f"No numeric data rows after StartOfData in '{filename}'")
    return pd.DataFrame(data_rows, columns=columns)


def _read_table_section(raw_bytes: bytes, filename: str) -> tuple[pd.DataFrame, str]:
    """Find the measurement-table header and return its rows and preceding metadata."""
    lines = _decode_text(raw_bytes).splitlines()
    for row_index, line in enumerate(lines):
        if not line.strip():
            continue
        if re.sub(r"[^a-z]", "", line.lower()) == "startofdata":
            table = _read_ta_export(lines, row_index, filename)
            return table, "\n".join(lines[:row_index])
        for delimiter in (",", ";", "\t"):
            try:
                columns = next(csv.reader([line], delimiter=delimiter))
            except csv.Error:
                continue
            if any(
                re.search(r"\b(?:range|program|direction|unit)\b|:", column, re.I)
                for column in columns
            ):
                continue
            kinds = {_column_kind(column.strip()) for column in columns}
            if "temperature" not in kinds or "heat_flow" not in kinds:
                continue
            table_text = "\n".join(lines[row_index:])
            table = pd.read_csv(
                io.StringIO(table_text),
                sep=delimiter,
                decimal="," if delimiter == ";" else ".",
                engine="python",
            )
            preamble = "\n".join(lines[:row_index])
            return table, preamble
    raise ValueError(f"No DSC measurement table found in '{filename}'")


def parse_dsc_data_file(
    raw_bytes: bytes, filename: str
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Parse metadata before the table and return normalized measurement data."""
    table, preamble = _read_table_section(raw_bytes, filename)
    normalized, metadata = normalize_dsc_table(table)
    extracted = extract_from_header_text(preamble, filename)
    extracted.update(metadata)
    extracted["extraction_source"] = "header_parser"
    return normalized, extracted


def _rate_unit(raw: str | None) -> str | None:
    if not raw:
        return None
    return (
        raw.replace("°", "")
        .replace("º", "")
        .replace(" ", "")
        .replace("c", "C")
        .replace("k", "K")
    )


def _rate_c_per_min(value: Decimal, unit: str) -> Decimal:
    if unit.endswith("/s"):
        return value * 60
    if unit.endswith("/h"):
        return value / 60
    return value


def extract_from_header_text(  # pylint: disable=too-many-branches,too-many-statements,too-many-locals
    header_text: str, filename: str
) -> dict[str, Any]:
    """Pull run conditions out of a free-text header and normalize temperature values."""
    out: dict[str, Any] = {}
    raw_header: dict[str, str | list[str]] = {}

    for line in header_text.splitlines()[:200]:
        stripped = line.strip()
        if not stripped:
            continue

        key_value = re.match(r"^[#;/\s]*([^:=\t]{1,60}?)\s*[:=\t]\s*(.+)$", stripped)
        if key_value and not key_value.group(1).strip().replace(".", "").isdigit():
            key = key_value.group(1).strip()
            value = key_value.group(2).strip()
            existing = raw_header.get(key)
            if existing is None:
                raw_header[key] = value
            elif isinstance(existing, list):
                existing.append(value)
            else:
                raw_header[key] = [existing, value]

        metadata_line = re.sub(
            r"^[#;/\s]*xcomment\s*[:=\t]\s*", "", stripped, flags=re.I
        )

        if match := HEADER_PATTERNS["endotherm_dir"].search(metadata_line):
            out["endothermic_direction"] = (
                "up" if match.group(1).lower().startswith("up") else "down"
            )
        elif match := HEADER_PATTERNS["exo_direction"].search(metadata_line):
            out["endothermic_direction"] = (
                "down" if match.group(1).lower().startswith("up") else "up"
            )

        if match := HEADER_PATTERNS["sample_name"].match(metadata_line):
            out["sample_name"] = match.group(1).strip()
        if match := HEADER_PATTERNS["sample_mass"].match(metadata_line):
            value = _dec(match.group(1))
            raw_unit = match.group(2)
            unit = (
                raw_unit.lower().replace("µ", "u").replace("μ", "u")
                if raw_unit
                else None
            )
            if value is not None:
                out["sample_mass_value"] = value
                out["sample_mass_unit"] = unit
                if unit in ("mg", "g", "ug"):
                    out["sample_mass_mg"] = float(
                        value * {"mg": 1, "g": 1000, "ug": Decimal("0.001")}[unit]
                    )
        if match := HEADER_PATTERNS["heating_rate"].match(
            metadata_line
        ) or METHOD_HEATING_RATE.search(metadata_line):
            value = _dec(match.group(1))
            unit = _rate_unit(match.group(2))
            if value is not None:
                out["heating_rate_value"] = value
                out["heating_rate_unit"] = unit
                if unit is not None:
                    value_c_per_min = _rate_c_per_min(value, unit)
                    out["heating_rate_value"] = value_c_per_min
                    out["heating_rate_unit"] = "C/min"
                    out["heating_rate_C_per_min"] = float(value_c_per_min)
        if match := HEADER_PATTERNS["crucible"].match(metadata_line):
            text = match.group(1).strip()
            out["crucible_type"] = text
            lower = text.lower()
            for config in ("pinhole", "hermetic", "open"):
                if config in lower:
                    out["crucible_lid_config"] = config
                    break
        if match := HEADER_PATTERNS["purge_gas"].match(metadata_line):
            out["purge_gas"] = match.group(1).strip()
            if match.group(2):
                out["purge_flow_value"] = _dec(match.group(2))
                out["purge_flow_unit"] = match.group(3).lower()
        if match := HEADER_PATTERNS["temp_range"].match(metadata_line):
            start = _dec(match.group(1))
            end = _dec(match.group(2))
            unit = match.group(3) or "C"
            if start is not None and end is not None:
                out["temp_start_value"] = _temperature_c(start, unit)
                out["temp_end_value"] = _temperature_c(end, unit)
                out["temp_range_unit"] = "C"

    out["raw_header_json"] = raw_header
    out.setdefault("sample_name", Path(filename).stem)
    return out


def parse_dsc_header_and_text(
    raw_bytes: bytes, filename: str
) -> tuple[dict[str, Any], str]:
    """Extract metadata and return the preamble text before the measurement table."""
    try:
        table, preamble = _read_table_section(raw_bytes, filename)
        llm_header_text = preamble
    except (pd.errors.ParserError, UnicodeError, ValueError):
        preamble = _decode_text(raw_bytes)
        llm_header_text = ""
        table = None
    fields = extract_from_header_text(preamble, filename)
    if table is not None:
        try:
            _, units = normalize_dsc_table(table)
        except ValueError:
            return fields, llm_header_text
        fields.update(units)
    fields["extraction_source"] = "header_parser"
    return fields, llm_header_text


def parse_dsc_header(raw_bytes: bytes, filename: str) -> dict[str, Any]:
    """Extract metadata from the file preamble before its measurement table."""
    fields, _ = parse_dsc_header_and_text(raw_bytes, filename)
    return fields
