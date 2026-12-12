# pylint: disable=too-many-arguments,too-many-locals

import base64
import io
from dataclasses import dataclass, field
import math
from pathlib import Path
from typing import Any
import numexpr
import numpy as np
import pandas as pd
from langchain.tools import tool, ToolRuntime
from matplotlib.figure import Figure
from app.tools.DSCReader import read_standardized_dsc_file
from app.tools.GlassTransitionAnalysis import (
    VisionModelError,
    analyze_dsc_with_visual_agent,
    default_tg_reference_examples,
)
from app.tools.MeltingPointAnalysis import find_melting_point
from app.tools.EnthalpyAnalysis import analyze_enthalpy, plot_enthalpy
from app.tools.HeatingRate import calculate_heating_rate, plot_heating_rate

MASS_UNITS = {"mg", "g", "ug"}
RATE_UNITS = {"C/min", "K/min", "C/s", "K/s"}
STANDARD_UNITS = {
    "temperature_unit": ("C", "temperature"),
    "heat_flow_unit": ("mW", "heat flow"),
    "time_unit": ("s", "time"),
}


@dataclass
class SessionContext:
    """Per-session state, passed to every tool call. Changes made by tools persist."""

    session_id: str
    # Directory where the session's uploaded files are stored
    upload_dir: Path | None = None
    # File names (not paths) of the uploaded DSC files, relative to upload_dir
    current_dsc_file: str | None = None
    dsc_files_available: list[str] = field(default_factory=list)
    metadata_by_file: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Model the user chose for the current message; tools that call a model use it
    model: str | None = None

    def dsc_file_path(self, file_name: str) -> str:
        """Construct the full path of an uploaded DSC file from its name."""
        if self.upload_dir is None:
            return file_name
        return str(self.upload_dir / file_name)


def _meta_float(metadata, *keys):
    """Read a numeric metadata value, returning None if missing or NaN."""
    for key in keys:
        try:
            value = float((metadata or {}).get(key))
        except (TypeError, ValueError):
            continue
        if np.isfinite(value):
            return value
    return None


def _missing_unit_metadata(
    metadata: dict[str, Any], required: tuple[str, ...]
) -> list[str]:
    """Return required canonical units absent from this file's session metadata."""
    return [
        label
        for key in required
        for expected, label in (STANDARD_UNITS[key],)
        if metadata.get(key) != expected
    ]


def _unit_preflight_message(
    file_name: str, metadata: dict[str, Any], required: tuple[str, ...]
) -> str | None:
    missing = _missing_unit_metadata(metadata, required)
    if not missing:
        return None
    return (
        f"Cannot analyze '{file_name}' yet. Ask the user for the source units for "
        + ", ".join(missing)
        + " and request a file with those units labeled in its column headers. "
        "The tools normalize data to °C, mW and s."
    )


def _enthalpy_metadata_status(
    metadata: dict[str, Any],
) -> tuple[list[str], bool | None, float | None, float | None, bool | None]:
    """Return missing enthalpy prerequisites and their normalized values."""
    missing = _missing_unit_metadata(
        metadata, ("temperature_unit", "heat_flow_unit", "time_unit")
    )
    if missing:
        missing = [f"source units for {unit}" for unit in missing]

    direction = metadata.get("endothermic_direction")
    endo_up = direction == "up" if direction in ("up", "down") else None
    if endo_up is None:
        missing.append("whether endothermic peaks point up or down")

    heating_rate = _meta_float(metadata, "heating_rate_C_per_min")
    if heating_rate is None or heating_rate <= 0:
        heating_rate = None
        missing.append("the heating rate in °C/min")

    sample_mass = _meta_float(metadata, "sample_mass_mg")
    if sample_mass is not None and sample_mass <= 0:
        sample_mass = None

    raw_normalized = metadata.get("is_mass_normalized")
    if isinstance(raw_normalized, (bool, np.bool_)):
        heat_flow_normalized = bool(raw_normalized)
        if not heat_flow_normalized and sample_mass is None:
            missing.append("the sample mass in mg")
    else:
        heat_flow_normalized = None
        missing.append(
            "whether heat flow is already normalized per gram; if not, the sample mass in mg"
        )

    return missing, endo_up, heating_rate, sample_mass, heat_flow_normalized


@tool(
    "set_metadata",
    description=(
        "Remember metadata the USER told you for the currently selected DSC file for "
        "this session only, using "
        "their exact values and units. Call it whenever the user answers a question about "
        "sample mass, heating rate, endotherm direction or heat-flow normalization. "
        "Never call it with a value the user did not state. For source units, ask for "
        "a file with units labeled in the measurement column headers; do not guess or "
        "manually override them. sample_mass_unit is required and must be mg, g or ug; "
        "heating_rate_unit is "
        "required and must be C/min, K/min, C/s or K/s; endothermic_direction "
        "is 'up' or 'down' (the way endothermic peaks point on the plot); "
        "heat_flow_normalized is true when the heat flow is already per gram (mW/mg or W/g). "
        "Use confirm to accept a value found in the file as it is, e.g. "
        "['sample_mass'] after the user agrees."
    ),
)
async def set_metadata(  # pylint: disable=too-many-positional-arguments,too-many-return-statements,too-many-branches
    runtime: ToolRuntime[SessionContext],
    sample_mass: float | None = None,
    sample_mass_unit: str | None = None,
    heating_rate: float | None = None,
    heating_rate_unit: str | None = None,
    endothermic_direction: str | None = None,
    heat_flow_normalized: bool | None = None,
    confirm: list[str] | None = None,
) -> str:
    ctx = runtime.context
    if ctx is None:
        return "No session is currently active."
    name = ctx.current_dsc_file
    if name is None:
        return "No DSC file is currently selected."

    changes: dict[str, Any] = {}
    if sample_mass is not None:
        if sample_mass_unit is None:
            return "Please provide the sample-mass unit (mg, g or ug); it cannot be assumed."
        unit = sample_mass_unit.replace("µ", "u").replace("μ", "u").lower()
        if not math.isfinite(sample_mass) or sample_mass <= 0 or unit not in MASS_UNITS:
            return f"Sample mass must be positive, in mg, g or ug (got {sample_mass} {unit})."
        mass_mg = sample_mass * {"mg": 1, "g": 1000, "ug": 0.001}[unit]
        changes["sample_mass_mg"] = mass_mg
        changes["sample_mass_value"] = mass_mg
        changes["sample_mass_unit"] = "mg"
    if heating_rate is not None:
        if heating_rate_unit is None:
            return (
                "Please provide the heating-rate unit (C/min, K/min, C/s or K/s); "
                "it cannot be assumed."
            )
        unit = (
            heating_rate_unit.replace("°", "")
            .replace("º", "")
            .replace(" ", "")
            .replace("c", "C")
            .replace("k", "K")
        )
        if (
            not math.isfinite(heating_rate)
            or heating_rate <= 0
            or unit not in RATE_UNITS
        ):
            return f"Heating rate must be positive, in C/min, K/min, C/s or K/s (got {heating_rate} {unit})."
        rate = heating_rate * (60 if unit.endswith("/s") else 1)
        changes["heating_rate_C_per_min"] = rate
        changes["heating_rate_value"] = rate
        changes["heating_rate_unit"] = "C/min"
    if endothermic_direction is not None:
        if endothermic_direction.lower() not in ("up", "down"):
            return "endothermic_direction must be 'up' or 'down'."
        changes["endothermic_direction"] = endothermic_direction.lower()
    if heat_flow_normalized is not None:
        changes["is_mass_normalized"] = heat_flow_normalized
    if not changes and not confirm:
        return "Nothing to record: no value or confirmation was given."

    metadata = ctx.metadata_by_file.setdefault(name, {})
    metadata.update(changes)
    if confirm:
        confirmed_fields = set(metadata.get("confirmed_fields", []))
        confirmed_fields.update(confirm)
        metadata["confirmed_fields"] = sorted(confirmed_fields)
    return f"Remembered for '{name}' this session: {', '.join(changes) or 'confirmations'}."


@tool(
    "enthalpy_analysis",
    description=(
        "Calculate the enthalpy (J/g) of one thermal event, e.g. the enthalpy of fusion, "
        "in the currently selected DSC file. Two independent estimates are returned: "
        "(1) a fit of the analytical DSC_N(T) model (Ghanbari et al. 2023), and "
        "(2) baseline-corrected numerical integration. Also returns the equilibrium "
        "melting temperature Tm0, peak, onset and endset temperatures, fit quality and "
        "warnings. Before running, check get_metadata. This tool uses only session metadata "
        "and will refuse to calculate unless units, endothermic direction, heating rate, "
        "and heat-flow normalization are known. If anything is missing, ask the user and "
        "record their answer with set_metadata; never guess. The sample mass (mg) is "
        "required unless heat flow is already normalized per gram. Use t_min/t_max to "
        "isolate the event and to exclude a "
        "decomposition exotherm that follows melting. event is 'endothermic' for melting "
        "and 'exothermic' for crystallization or decomposition. baseline is 'linear' or "
        "'sigmoidal' (use sigmoidal if the baseline steps across the peak)."
    ),
)
def enthalpy_analysis(
    runtime: ToolRuntime[SessionContext],
    event: str = "endothermic",
    t_min: float | None = None,
    t_max: float | None = None,
    fit_dcp: bool = True,
) -> str | list[dict]:
    context = runtime.context
    if context is None:
        return "No session is currently active."
    file_name = context.current_dsc_file
    if file_name is None:
        return "No DSC file is currently selected."

    metadata = context.metadata_by_file.get(file_name, {})
    missing, endo_up, heating_rate, sample_mass, heat_flow_normalized = (
        _enthalpy_metadata_status(metadata)
    )
    if missing:
        return (
            "Cannot run enthalpy analysis yet. Ask the user for or confirm: "
            + "; ".join(missing)
            + ". Record provided values with set_metadata, then retry."
        )
    assert endo_up is not None
    assert heating_rate is not None
    assert heat_flow_normalized is not None

    file_path = context.dsc_file_path(file_name)
    try:
        df = read_standardized_dsc_file(file_path)
    except (OSError, ValueError, pd.errors.ParserError) as exc:
        return f"Could not read DSC file '{file_name}': {exc}"

    data = df.dropna(subset=["temperature_C", "heat_flow_mW"]).sort_values(
        "temperature_C"
    )
    try:
        result = analyze_enthalpy(
            data["temperature_C"].to_numpy(),
            data["heat_flow_mW"].to_numpy(),
            heating_rate=heating_rate,
            sample_mass=sample_mass,
            already_normalized=heat_flow_normalized,
            endo_up=endo_up,
            event=event,
            t_min=t_min,
            t_max=t_max,
            fit_dcp=fit_dcp,
        )
    except (ValueError, TypeError, IndexError, np.linalg.LinAlgError) as exc:
        return f"Enthalpy analysis failed for '{file_name}': {exc}"

    fit = result.fit

    def fmt(value):
        return "n/a" if value is None else f"{value:.2f} °C"

    summary = (
        f"Enthalpy analysis of '{file_name}' ({event} event, window "
        f"{result.window[0]:.1f} to {result.window[1]:.1f} °C, "
        f"{heating_rate:g} °C/min). "
        f"DSC_N(T) fit: dH = {fit.dH_J_per_g:.2f} ± {fit.dH_J_per_g_err:.2f} J/g, "
        f"Tm0 = {fit.Tm0:.2f} ± {fit.Tm0_err:.2f} °C, peak {fmt(fit.t_peak)}, "
        f"onset {fmt(fit.t_onset)}, endset {fmt(fit.t_endset)}, R² = {fit.r_squared:.4f}, "
        f"alpha = {fit.params['alpha']:.3g} 1/K, beta = {fit.params['beta']:.3g} 1/K², "
        f"dCp = {fit.params['dCp']:.3g} W/(g·K). "
        f"Quality check: {'passed' if result.ok else 'NOT passed'}."
    )
    if result.warnings:
        summary += " Warnings: " + "; ".join(result.warnings) + "."

    fig = plot_enthalpy(result)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight")
    return [
        {"type": "text", "text": summary},
        {
            "type": "image",
            "base64": base64.b64encode(buf.getvalue()).decode("ascii"),
            "mime_type": "image/png",
        },
    ]


def _heating_rate_arrays(df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray] | None:
    """Return finite temperature/time pairs, or None when they are unavailable."""
    required = ("time_s", "temperature_C")
    if any(column not in df.columns for column in required):
        return None

    data = df[list(required)].apply(pd.to_numeric, errors="coerce").dropna()
    if len(data) < 2 or data["time_s"].nunique() < 2:
        return None

    return data["temperature_C"].to_numpy(), data["time_s"].to_numpy()


@tool(
    "dsc_file_status",
    description="List which DSC files are available and which one is currently selected.",
)
def dsc_file_status(runtime: ToolRuntime[SessionContext]) -> str:
    context = runtime.context
    return f"Available DSC Files: {', '.join(context.dsc_files_available)}, Current: {context.current_dsc_file}"


@tool(
    "select_dsc_file",
    description="Select a DSC file to be the current one for subsequent operations.",
)
def select_dsc_file(runtime: ToolRuntime[SessionContext], file_name: str) -> str:
    context = runtime.context
    if file_name not in context.dsc_files_available:
        return f"File '{file_name}' is not available. Available files: {', '.join(context.dsc_files_available)}"
    context.current_dsc_file = file_name
    return f"Selected DSC file: {file_name}"


@tool(
    "get_metadata",
    description=(
        "Read metadata and normalized units for the currently selected DSC file this "
        "session. Always check this before analysis; do not infer missing values."
    ),
)
def get_metadata(runtime: ToolRuntime[SessionContext]) -> str:
    context = runtime.context
    if context is None:
        return "No session is currently active."
    file_name = context.current_dsc_file
    if file_name is None:
        return "No DSC file is currently selected."
    metadata = context.metadata_by_file.get(file_name)

    if not metadata:
        return f"No metadata available for DSC file '{file_name}'."

    return f"Metadata for '{file_name}': {metadata}"


@tool(
    "plot_dsc",
    description=(
        "Plot heat flow against temperature for the currently selected DSC file "
        "and return the plot as an image, together with a short numeric summary. "
        "Optionally, limit the temperature range of the plot."
    ),
)
def plot_dsc(
    runtime: ToolRuntime[SessionContext],
    start_temp: float | None = None,
    end_temp: float | None = None,
) -> str | list[dict]:
    file_name = runtime.context.current_dsc_file
    if file_name is None:
        return "No DSC file is currently selected."
    metadata = runtime.context.metadata_by_file.get(file_name, {})
    unit_error = _unit_preflight_message(
        file_name, metadata, ("temperature_unit", "heat_flow_unit")
    )
    if unit_error:
        return unit_error
    file_path = runtime.context.dsc_file_path(file_name)

    try:
        df = read_standardized_dsc_file(file_path)
    except (OSError, ValueError, pd.errors.ParserError) as exc:
        return f"Could not read DSC file '{file_name}': {exc}"

    # Plot with the object-oriented API, since pyplot is not thread-safe
    fig = Figure(figsize=(8, 5), dpi=100)
    ax = fig.add_subplot()
    if start_temp is not None and end_temp is not None:
        df = df[(df["temperature_C"] >= start_temp) & (df["temperature_C"] <= end_temp)]
    ax.plot(df["temperature_C"], df["heat_flow_mW"], linewidth=1)
    ax.set_xlabel("Temperature (°C)")
    ax.set_ylabel("Heat flow (mW)")
    ax.grid(True, alpha=0.3)
    if metadata:
        sample_name = metadata.get("sample_name", file_name)
        heating_rate = metadata.get(
            "heating_rate", metadata.get("heating_rate_C_per_min")
        )
        title = str(sample_name)
        if heating_rate is not None and not pd.isna(heating_rate):
            title += f" ({heating_rate} °C/min)"
        ax.set_title(title)

    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight")

    summary = (
        f"Plot of heat flow against temperature for '{file_name}'. "
        f"{len(df)} data points, temperature range "
        f"{df['temperature_C'].min():.2f} to {df['temperature_C'].max():.2f} °C, "
        f"heat flow range {df['heat_flow_mW'].min():.4f} to "
        f"{df['heat_flow_mW'].max():.4f} mW."
    )
    if metadata:
        summary += f" Metadata: {metadata}"

    return [
        {"type": "text", "text": summary},
        {
            "type": "image",
            "base64": base64.b64encode(buf.getvalue()).decode("ascii"),
            "mime_type": "image/png",
        },
    ]


@tool(
    "calculate_heating_rate",
    description=(
        "Calculate the heating rate from temperature and time data."
        " The heating rate is calculated using a least squares fit assuming linear heating."
        "Use this tool when metadata from the DSC file does not provide a heating rate, "
        "or when you want to verify the heating rate from the actual data."
    ),
)
def get_calculated_heating_rate(
    runtime: ToolRuntime[SessionContext],
) -> str:
    file_name = runtime.context.current_dsc_file
    if file_name is None:
        return "No DSC file is currently selected."
    metadata = runtime.context.metadata_by_file.get(file_name, {})
    unit_error = _unit_preflight_message(
        file_name, metadata, ("time_unit", "temperature_unit")
    )
    if unit_error:
        return unit_error

    file_path = runtime.context.dsc_file_path(file_name)

    try:
        df = read_standardized_dsc_file(file_path)
    except (OSError, ValueError, pd.errors.ParserError) as exc:
        return f"Could not read DSC file '{file_name}': {exc}"

    arrays = _heating_rate_arrays(df)
    if arrays is None:
        return (
            f"DSC file '{file_name}' does not contain usable numeric "
            "'time_s' and 'temperature_C' data."
        )

    # Calculate the heating rate
    heating_rate, r_squared = calculate_heating_rate(*arrays)

    return f"The heating rate is {heating_rate:.4f} °C/min with an R-squared value of {r_squared:.4f}."


@tool(
    "plot_heating_rate",
    description=(
        "Plot the heating rate from temperature and time data."
        "The heating rate is calculated using a least squares fit assuming linear heating."
    ),
)
def get_plot_heating_rate(
    runtime: ToolRuntime[SessionContext],
) -> str | list[dict]:
    file_name = runtime.context.current_dsc_file
    if file_name is None:
        return "No DSC file is currently selected."
    metadata = runtime.context.metadata_by_file.get(file_name, {})
    unit_error = _unit_preflight_message(
        file_name, metadata, ("time_unit", "temperature_unit")
    )
    if unit_error:
        return unit_error

    file_path = runtime.context.dsc_file_path(file_name)

    try:
        df = read_standardized_dsc_file(file_path)
    except (OSError, ValueError, pd.errors.ParserError) as exc:
        return f"Could not read DSC file '{file_name}': {exc}"

    arrays = _heating_rate_arrays(df)
    if arrays is None:
        return (
            f"DSC file '{file_name}' does not contain usable numeric "
            "'time_s' and 'temperature_C' data."
        )

    image = plot_heating_rate(*arrays)

    buf = io.BytesIO()
    image.savefig(buf, format="png", bbox_inches="tight")

    return [
        {
            "type": "image",
            "base64": base64.b64encode(buf.getvalue()).decode("ascii"),
            "mime_type": "image/png",
        },
        {"type": "text", "text": f"Heating rate plot for '{file_name}'."},
    ]


@tool(
    "get_heat_flow_at_temperature",
    description=(
        "Get the heat flow value at a specific temperature from the currently selected DSC file."
    ),
)
def get_heat_flow_at_temperature(
    runtime: ToolRuntime[SessionContext], temperature: float
) -> str:
    file_name = runtime.context.current_dsc_file
    if file_name is None:
        return "No DSC file is currently selected."
    metadata = runtime.context.metadata_by_file.get(file_name, {})
    unit_error = _unit_preflight_message(
        file_name, metadata, ("temperature_unit", "heat_flow_unit")
    )
    if unit_error:
        return unit_error
    file_path = runtime.context.dsc_file_path(file_name)

    try:
        df = read_standardized_dsc_file(file_path)
    except (OSError, ValueError, pd.errors.ParserError) as exc:
        return f"Could not read DSC file '{file_name}': {exc}"

    # Find the closest temperature in the DataFrame
    closest_idx = (df["temperature_C"] - temperature).abs().idxmin()
    closest_temp = df.loc[closest_idx, "temperature_C"]
    heat_flow = df.loc[closest_idx, "heat_flow_mW"]

    return (
        f"At {closest_temp:.2f} °C, the heat flow is {heat_flow:.4f} mW "
        f"in the DSC file '{file_name}'."
    )


def extreme_value_in_range(
    runtime: ToolRuntime[SessionContext], start_t: float, end_t: float, find_max: bool
) -> str:
    file_name = runtime.context.current_dsc_file
    if file_name is None:
        return "No DSC file is currently selected."
    metadata = runtime.context.metadata_by_file.get(file_name, {})
    unit_error = _unit_preflight_message(
        file_name, metadata, ("temperature_unit", "heat_flow_unit")
    )
    if unit_error:
        return unit_error
    file_path = runtime.context.dsc_file_path(file_name)

    try:
        df = read_standardized_dsc_file(file_path)
    except (OSError, ValueError, pd.errors.ParserError) as exc:
        return f"Could not read DSC file '{file_name}': {exc}"

    # Filter the DataFrame to the specified temperature range
    filtered_df = df[(df["temperature_C"] >= start_t) & (df["temperature_C"] <= end_t)]

    if filtered_df.empty:
        return f"No data points found in the range [{start_t}, {end_t}] °C."

    # Find the extreme heat flow value and its corresponding temperature
    if find_max:
        extreme_row = filtered_df.loc[filtered_df["heat_flow_mW"].idxmax()]
        extreme_type = "Maximum"
    else:
        extreme_row = filtered_df.loc[filtered_df["heat_flow_mW"].idxmin()]
        extreme_type = "Minimum"

    extreme_temp = extreme_row["temperature_C"]
    extreme_heat_flow = extreme_row["heat_flow_mW"]

    return f"""{extreme_type} heat flow in the range [{start_t}, {end_t}]
    °C is {extreme_heat_flow:.4f} mW at {extreme_temp:.2f} °C."""


@tool(
    "max_value_in_range",
    description=(
        """Get the maximum value in the range [start_t, end_t]. 
        The interval is a range in temperature and the return value is a tuple of (t, y)
        where t is the temperature of the maximum and y is the maximum heat flow value itself."""
    ),
)
def max_value_in_range(
    runtime: ToolRuntime[SessionContext], start_t: float, end_t: float
) -> str:
    return extreme_value_in_range(runtime, start_t, end_t, find_max=True)


@tool(
    "min_value_in_range",
    description=("Same as max_value_in_range but returns the minimum value instead."),
)
def min_value_in_range(
    runtime: ToolRuntime[SessionContext], start_t: float, end_t: float
) -> str:
    return extreme_value_in_range(runtime, start_t, end_t, find_max=False)


@tool(
    "melting_point_analysis",
    description=(
        "Perform a melting point analysis on the currently selected DSC file. "
        "Set endo_up from the user's confirmed convention. The signal is "
        "normalized for peak detection, while reported heat-flow values retain "
        "the raw sign. Returns the melting point and fitted baseline/event-edge "
        "ranges."
    ),
)
def melting_point_analysis(
    runtime: ToolRuntime[SessionContext], endo_up: bool, smoothing_window: int = 11
) -> str:
    file_name = runtime.context.current_dsc_file
    if file_name is None:
        return "No DSC file is currently selected."
    metadata = runtime.context.metadata_by_file.get(file_name, {})
    unit_error = _unit_preflight_message(
        file_name, metadata, ("temperature_unit", "heat_flow_unit")
    )
    if unit_error:
        return unit_error
    file_path = runtime.context.dsc_file_path(file_name)

    try:
        df = read_standardized_dsc_file(file_path)
    except (OSError, ValueError, pd.errors.ParserError) as exc:
        return f"Could not read DSC file '{file_name}': {exc}"

    # The analysis expects sorted 'Temperature' and 'HeatFlow' columns without gaps
    data = (
        df.rename(columns={"temperature_C": "Temperature", "heat_flow_mW": "HeatFlow"})
        .dropna(subset=["Temperature", "HeatFlow"])
        .sort_values("Temperature")
        .reset_index(drop=True)
    )

    try:
        result = find_melting_point(data, smoothing_window, endo_up=endo_up)
    except (ValueError, TypeError, IndexError, np.linalg.LinAlgError) as exc:
        return f"Melting point analysis failed for '{file_name}': {exc}"

    melting_t, melting_heat_flow = result["melting_point"]
    plateau_start, plateau_end = result["plateau_region"]
    decline_start, decline_end = result["decline_region"]
    temperature = data["Temperature"]

    return (
        f"Melting point of '{file_name}': {melting_t:.2f} °C "
        f"(heat flow {melting_heat_flow:.4f} mW). "
        f"Baseline fitted over {temperature[plateau_start]:.2f} to "
        f"{temperature[plateau_end]:.2f} °C, slope {result['baseline_fit'][0]:.4f} mW/°C. "
        f"Event edge fitted over {temperature[decline_start]:.2f} to "
        f"{temperature[decline_end]:.2f} °C, slope {result['decline_fit'][0]:.4f} mW/°C."
    )


@tool(
    "glass_transition_analysis",
    description=(
        "Perform a glass transition analysis on the currently selected DSC file. "
        "Set endo_up from the user's confirmed convention. The visual model "
        "normalizes the plot so endotherms point down, and the solver accounts "
        "for the corresponding raw heat-flow sign. "
        "Returns the glass transition temperature Tg (midpoint between onset and "
        "endset), the onset, endset and inflection temperatures, and the baseline "
        "heat flow levels."
    ),
)
def glass_transition_analysis(  # pylint: disable=too-many-return-statements
    runtime: ToolRuntime[SessionContext], endo_up: bool
) -> str:
    file_name = runtime.context.current_dsc_file
    if file_name is None:
        return "No DSC file is currently selected."
    metadata = runtime.context.metadata_by_file.get(file_name, {})
    unit_error = _unit_preflight_message(
        file_name, metadata, ("temperature_unit", "heat_flow_unit")
    )
    if unit_error:
        return unit_error
    file_path = runtime.context.dsc_file_path(file_name)

    try:
        df = read_standardized_dsc_file(file_path)
    except (OSError, ValueError, pd.errors.ParserError) as exc:
        return f"Could not read DSC file '{file_name}': {exc}"

    # The analysis expects data sorted by temperature without gaps
    data = df.dropna(subset=["temperature_C", "heat_flow_mW"]).sort_values(
        "temperature_C"
    )

    try:
        gt = analyze_dsc_with_visual_agent(
            data["temperature_C"].to_numpy(),
            data["heat_flow_mW"].to_numpy(),
            default_tg_reference_examples(),
            endo_up=endo_up,
            model=runtime.context.model,
        )
    except (OSError, ValueError, TypeError, IndexError, np.linalg.LinAlgError) as exc:
        return f"Glass transition analysis failed for '{file_name}': {exc}"
    except VisionModelError as exc:
        return (
            f"Glass transition analysis is not available: {exc} Tell the user that "
            "the selected model must accept images. Do not "
            "estimate Tg yourself."
        )

    if gt is None:
        return f"No glass transition was detected in '{file_name}'."

    return (
        f"Glass transition of '{file_name}': Tg = {gt.tg:.2f} °C "
        f"(midpoint between onset and endset). "
        f"Onset {gt.t_onset:.2f} °C, endset {gt.t_endset:.2f} °C, "
        f"inflection point {gt.t_inflection:.2f} °C. "
        f"Pre-transition baseline {gt.hf_pre:.4f} mW (level at {gt.t_pre:.2f} °C), "
        f"post-transition baseline {gt.hf_post:.4f} mW (level at {gt.t_post:.2f} °C), "
        f"step height {gt.hf_pre - gt.hf_post:.4f} mW. "
        f"Tangent slope at inflection {gt.slope:.4f} mW/°C."
    )


@tool(
    "calculator",
    description=(
        "Evaluate a single-line math expression, e.g. '37593 * 67' or 'sqrt(2) * pi.' "
        "Uses numexpr syntax (supports +, -, *, /, **, sqrt, sin, cos, log, exp, etc.)."
    ),
)
def calculator(expression: str) -> str:
    result = numexpr.evaluate(
        expression.strip(),
        global_dict={},
        local_dict={"pi": math.pi, "e": math.e},
    )
    return str(result)


TOOLS = [
    dsc_file_status,
    select_dsc_file,
    set_metadata,
    get_metadata,
    plot_dsc,
    get_heat_flow_at_temperature,
    max_value_in_range,
    min_value_in_range,
    melting_point_analysis,
    glass_transition_analysis,
    enthalpy_analysis,
    get_calculated_heating_rate,
    get_plot_heating_rate,
    calculator,
]
