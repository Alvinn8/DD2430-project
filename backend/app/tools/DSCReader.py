"""Reader utilities for DSC input data files."""

# pylint: disable=invalid-name

from pathlib import Path

import pandas as pd

from app.services.metadata_extractor import parse_dsc_data_file


def read_dsc_file(file_path):
    """
    Reads a DSC data file and returns a pandas DataFrame with the relevant columns.

    Parameters:
    - file_path: str, path to the DSC data file.

    Returns:
    - df: pandas DataFrame containing the Temperature and HeatFlow columns.
    """
    df = pd.read_csv(file_path, encoding="utf-16")

    return df


def read_standardized_dsc_file(file_path):
    """
    Reads a DSC CSV and converts supported measurement units to standard units.

    Parameters:
    - file_path: str, path to a CSV with time, temperature and heat-flow columns.

    Returns:
    - df: DataFrame with time_s, temperature_C and heat_flow_mW columns.
    """
    path = Path(file_path)
    normalized, _ = parse_dsc_data_file(path.read_bytes(), path.name)
    return normalized
