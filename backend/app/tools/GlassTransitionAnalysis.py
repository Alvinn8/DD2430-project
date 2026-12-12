"""Visual proposal and deterministic analysis of DSC glass transitions."""

# pylint: disable=invalid-name

import base64
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any, NamedTuple, Optional

import numpy as np
from langchain_core.messages import HumanMessage, SystemMessage
from matplotlib.axes import Axes
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.ticker import MultipleLocator
from pydantic import BaseModel
from scipy.signal import savgol_filter

from app.config import settings
from app.models import GlassTransition
from app.services.llm_provider import get_chat_model

SMOOTH_WINDOW_C = 1.5
TANGENT_HALF_WIDTH_C = 1.0


class VisionModelError(RuntimeError):
    """The model could not be reached or could not read the plot image."""


class TgVisualDetection(BaseModel):
    """Structured visual decision and crop bounds returned by the vision model."""

    reasoning: str
    has_glass_transition: bool
    t_low: Optional[float] = None
    t_high: Optional[float] = None


@dataclass(frozen=True)
class FewShotExample:
    """A labeled thermogram image used to guide visual Tg detection."""

    image_path: Path
    has_glass_transition: bool
    t_low: Optional[float]
    t_high: Optional[float]
    explanation: str


class _ThreeTangentFit(NamedTuple):
    """Fitted tangent and baseline parameters for one Tg transition."""

    i_pre_end: int
    i_post_start: int
    t_inflection: float
    m_infl: float
    b_infl: float
    m_pre: float
    b_pre: float
    m_post: float
    b_post: float


SYSTEM_INSTRUCTIONS = """You analyze differential scanning calorimetry thermograms.
Decide whether the curve shows a permanent downward baseline step caused by a
glass transition (a heat-capacity shift). Distinguish that step from symmetric
melting endotherms that return to the original baseline, upward crystallization
exotherms, and gradual baseline drift.

Thermograms are visually normalized so endothermic features point down, whether
the raw data has endotherms up or down. For a glass transition, estimate wide
crop bounds [t_low, t_high], not tight
onset/endset corners. Place t_low well before downward curvature begins and
t_high well after the post-transition baseline and any enthalpic-relaxation dip
have returned to a stable level. Include roughly 20-30% of each baseline in
the crop. If no glass transition is present, set has_glass_transition=false
and both bounds to null. Explain the visual evidence in reasoning."""


def _validate_series(T: np.ndarray, HF: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Validate arrays and average heat flow for repeated temperature samples."""
    T = np.asarray(T, dtype=float)
    HF = np.asarray(HF, dtype=float)
    if T.ndim != 1 or HF.ndim != 1 or len(T) != len(HF):
        raise ValueError(
            "Temperature and heat-flow arrays must be one-dimensional and equal length."
        )
    if len(T) < 2 or not np.all(np.isfinite(T)) or not np.all(np.isfinite(HF)):
        raise ValueError("Temperature and heat-flow arrays must contain finite values.")
    temperature_steps = np.diff(T)
    if np.any(temperature_steps < 0):
        raise ValueError("Temperature values must be sorted in increasing order.")
    if np.any(temperature_steps == 0):
        T, inverse, counts = np.unique(T, return_inverse=True, return_counts=True)
        if len(T) < 2:
            raise ValueError("At least two distinct temperature values are required.")
        HF = np.bincount(inverse, weights=HF) / counts
    return T, HF


def render_dsc_for_agent(T: np.ndarray, HF: np.ndarray, endo_up: bool = False) -> str:
    """Render a DSC curve as a base64 PNG with endotherms visually pointing down."""
    T, HF = _validate_series(T, HF)
    span = float(np.max(T) - np.min(T))
    major_step = 20.0 if span > 100.0 else 10.0 if span > 50.0 else 5.0

    figure = Figure(figsize=(11, 6), dpi=120)
    FigureCanvasAgg(figure)
    axis: Axes = figure.add_subplot(1, 1, 1)
    axis.plot(T, HF, color="#1f2937", linewidth=1.5)
    axis.set_xlabel("Temperature (°C)")
    axis.set_ylabel("Heat Flow")
    axis.set_title(
        "Differential Scanning Calorimetry (endothermic down; orientation normalized)"
    )
    axis.xaxis.set_major_locator(MultipleLocator(major_step))
    axis.xaxis.set_minor_locator(MultipleLocator(major_step / 5.0))
    if endo_up:
        axis.invert_yaxis()
    axis.grid(which="major", axis="x", color="#64748b", linewidth=0.8, alpha=0.55)
    axis.grid(which="minor", axis="x", color="#94a3b8", linewidth=0.45, alpha=0.35)
    axis.grid(which="major", axis="y", color="#94a3b8", linewidth=0.5, alpha=0.3)
    figure.tight_layout()

    buffer = BytesIO()
    figure.savefig(buffer, format="png", dpi=120)
    figure.clear()
    return base64.b64encode(buffer.getvalue()).decode("utf-8")


def detect_tg_bounds_with_agent(
    T: np.ndarray,
    HF: np.ndarray,
    examples: list[FewShotExample],
    endo_up: bool = False,
    model: str | None = None,
) -> TgVisualDetection:
    """Propose Tg bounds with the raw endotherm direction normalized for vision."""
    T, HF = _validate_series(T, HF)
    content: list[str | dict[Any, Any]] = []
    for index, example in enumerate(examples, start=1):
        bounds = (
            f"[{example.t_low}, {example.t_high}] °C"
            if example.has_glass_transition
            else "not applicable"
        )
        content.append(
            {
                "type": "text",
                "text": (
                    f"Reference example {index}: "
                    f"has_glass_transition={example.has_glass_transition}; "
                    f"bounds={bounds}. {example.explanation}"
                ),
            }
        )
        image_data = base64.b64encode(example.image_path.read_bytes()).decode("utf-8")
        content.append(
            {
                "type": "image",
                "base64": image_data,
                "mime_type": "image/png",
            }
        )

    content.extend(
        [
            {
                "type": "text",
                "text": (
                    "Determine whether the target has a glass transition. The raw "
                    f"endotherm direction is {'up' if endo_up else 'down'}; the image "
                    "is normalized so endotherms appear down."
                ),
            },
            {
                "type": "image",
                "base64": render_dsc_for_agent(T, HF, endo_up=endo_up),
                "mime_type": "image/png",
            },
        ]
    )
    model_name = model or settings.DEFAULT_MODEL
    try:
        detector = get_chat_model(model_name, temperature=0.0).with_structured_output(
            TgVisualDetection
        )
        detection = detector.invoke(
            [
                SystemMessage(content=SYSTEM_INSTRUCTIONS),
                HumanMessage(content=content),
            ]
        )
        if not isinstance(detection, TgVisualDetection):
            detection = TgVisualDetection.model_validate(detection)
    # Errors differ by provider: missing package, auth, network, a model that does
    # not accept images, or output that does not match the schema.
    except Exception as exc:  # pylint: disable=broad-exception-caught
        raise VisionModelError(
            f"The model '{model_name}' could not analyze the plot: {exc}"
        ) from exc

    if detection.has_glass_transition:
        if detection.t_low is None or detection.t_high is None:
            raise ValueError("The visual detector must provide both Tg crop bounds.")
        if not np.isfinite(detection.t_low) or not np.isfinite(detection.t_high):
            raise ValueError("The visual detector returned non-finite Tg crop bounds.")
        detection.t_low = float(np.clip(detection.t_low, np.min(T), np.max(T)))
        detection.t_high = float(np.clip(detection.t_high, np.min(T), np.max(T)))
        if detection.t_low >= detection.t_high:
            raise ValueError("The visual detector returned invalid Tg crop bounds.")
    return detection


def _odd_window(width_c: float, T: np.ndarray) -> int:
    """Convert a window width in deg C to a valid odd number of samples."""
    spacing = float(np.median(np.diff(T)))
    window = max(int(round(width_c / spacing)), 5)
    if window % 2 == 0:
        window += 1
    max_window = len(T) if len(T) % 2 == 1 else len(T) - 1
    return min(window, max_window)


def _baseline_indices(dHF: np.ndarray, i_infl: int) -> tuple[int, int]:
    """Find pre- and post-transition baseline boundaries from the derivative."""
    count = len(dHF)
    min_points = max(3, int(0.15 * count))
    threshold = 0.15 * dHF[i_infl]

    i_pre_end = i_infl
    while i_pre_end > 0 and dHF[i_pre_end] < threshold:
        i_pre_end -= 1
    i_pre_end = max(i_pre_end, min_points - 1)

    i_post_start = i_infl
    while i_post_start < count - 1 and dHF[i_post_start] < threshold:
        i_post_start += 1

    # A relaxation overshoot can add a second derivative excursion after the
    # step. Start the post-baseline fit after its last significant excursion.
    significant = np.flatnonzero(
        (np.arange(count) > i_infl) & (np.abs(dHF) > abs(threshold))
    )
    if significant.size:
        i_post_start = max(i_post_start, int(significant[-1]) + 1)
    i_post_start = min(i_post_start, count - min_points)
    return i_pre_end, i_post_start


def _fit_inflection_tangent(
    T_sub: np.ndarray, HF_sub: np.ndarray
) -> tuple[np.ndarray, int, float, float, float]:
    """Smooth data, locate the inflection, and fit its local tangent."""
    window = _odd_window(SMOOTH_WINDOW_C, T_sub)
    HFs = np.asarray(
        savgol_filter(HF_sub, window_length=window, polyorder=3), dtype=float
    )
    dHF = np.gradient(HFs, T_sub)
    edge = int(0.15 * len(T_sub))
    i_infl = edge + int(np.argmin(dHF[edge : len(T_sub) - edge]))
    if dHF[i_infl] >= 0:
        raise ValueError("No downward baseline step was found inside the Tg bounds.")

    T_infl = float(T_sub[i_infl])
    tangent_points = np.abs(T_sub - T_infl) <= TANGENT_HALF_WIDTH_C
    if np.count_nonzero(tangent_points) < 3:
        tangent_points = np.zeros(len(T_sub), dtype=bool)
        tangent_points[max(0, i_infl - 1) : min(len(T_sub), i_infl + 2)] = True
    m_infl, b_infl = np.polyfit(T_sub[tangent_points], HF_sub[tangent_points], 1)
    return dHF, i_infl, T_infl, float(m_infl), float(b_infl)


def _fit_baselines(
    T_sub: np.ndarray, HF_sub: np.ndarray, dHF: np.ndarray, i_infl: int
) -> tuple[int, int, float, float, float, float]:
    """Partition and fit the pre- and post-transition baseline lines."""
    i_pre_end, i_post_start = _baseline_indices(dHF, i_infl)
    m_pre, b_pre = np.polyfit(T_sub[: i_pre_end + 1], HF_sub[: i_pre_end + 1], 1)
    m_post, b_post = np.polyfit(T_sub[i_post_start:], HF_sub[i_post_start:], 1)
    return (
        i_pre_end,
        i_post_start,
        float(m_pre),
        float(b_pre),
        float(m_post),
        float(b_post),
    )


def _fit_three_tangents(T_sub: np.ndarray, HF_sub: np.ndarray) -> _ThreeTangentFit:
    """Locate the transition, fit its tangent, and fit both baseline lines."""
    dHF, i_infl, T_infl, m_infl, b_infl = _fit_inflection_tangent(T_sub, HF_sub)
    (
        i_pre_end,
        i_post_start,
        m_pre,
        b_pre,
        m_post,
        b_post,
    ) = _fit_baselines(T_sub, HF_sub, dHF, i_infl)
    return _ThreeTangentFit(
        i_pre_end=i_pre_end,
        i_post_start=i_post_start,
        t_inflection=T_infl,
        m_infl=m_infl,
        b_infl=b_infl,
        m_pre=m_pre,
        b_pre=b_pre,
        m_post=m_post,
        b_post=b_post,
    )


def compute_tg_from_bounds(
    T: np.ndarray, HF: np.ndarray, t_low: float, t_high: float, endo_up: bool = False
) -> GlassTransition:
    """Compute Tg inside bounds, returning heat-flow values in the raw signal sign."""
    T, HF = _validate_series(T, HF)
    if t_low >= t_high:
        raise ValueError("The lower Tg bound must be less than the upper bound.")
    T_sub = T[(T >= t_low) & (T <= t_high)]
    HF_sub = HF[(T >= t_low) & (T <= t_high)]
    if len(T_sub) < 10:
        raise ValueError("At least 10 data points are required inside the Tg bounds.")

    raw_signal_sign = -1.0 if endo_up else 1.0
    HF_sub = raw_signal_sign * HF_sub
    fit = _fit_three_tangents(T_sub, HF_sub)
    if np.isclose(fit.m_pre, fit.m_infl) or np.isclose(fit.m_post, fit.m_infl):
        raise ValueError("A baseline is nearly parallel to the inflection tangent.")

    t_ons = float((fit.b_infl - fit.b_pre) / (fit.m_pre - fit.m_infl))
    t_end = float((fit.b_infl - fit.b_post) / (fit.m_post - fit.m_infl))
    if t_ons >= t_end:
        raise ValueError("Onset/endset intersections are inconsistent.")

    return GlassTransition(
        tg=(t_ons + t_end) / 2.0,
        t_onset=t_ons,
        t_endset=t_end,
        t_inflection=fit.t_inflection,
        hf_pre=float(raw_signal_sign * (fit.m_pre * t_ons + fit.b_pre)),
        hf_post=float(raw_signal_sign * (fit.m_post * t_end + fit.b_post)),
        t_pre=float(T_sub[fit.i_pre_end]),
        t_post=float(T_sub[fit.i_post_start]),
        slope=raw_signal_sign * fit.m_infl,
        intercept=raw_signal_sign * fit.b_infl,
    )


def analyze_dsc_with_visual_agent(
    T: np.ndarray,
    HF: np.ndarray,
    examples: list[FewShotExample],
    endo_up: bool = False,
    model: str | None = None,
) -> Optional[GlassTransition]:
    """Analyze Tg while accounting for the raw endotherm direction."""
    detection = detect_tg_bounds_with_agent(
        T, HF, examples, endo_up=endo_up, model=model
    )
    if not detection.has_glass_transition:
        return None
    if detection.t_low is None or detection.t_high is None:
        raise ValueError("The visual detector must provide both Tg crop bounds.")
    return compute_tg_from_bounds(
        T, HF, detection.t_low, detection.t_high, endo_up=endo_up
    )


def default_tg_reference_examples() -> list[FewShotExample]:
    """Return the four generated few-shot images shipped with the application."""
    directory = Path(__file__).with_name("tg_reference_examples")
    return [
        FewShotExample(
            image_path=directory / "positive_clean_step.png",
            has_glass_transition=True,
            t_low=35.0,
            t_high=65.0,
            explanation="A permanent downward heat-capacity step with sloped baselines.",
        ),
        FewShotExample(
            image_path=directory / "positive_relaxation_overshoot.png",
            has_glass_transition=True,
            t_low=35.0,
            t_high=70.0,
            explanation=(
                "A downward baseline step followed by a relaxation dip; the upper "
                "bound extends beyond the dip onto the recovered baseline."
            ),
        ),
        FewShotExample(
            image_path=directory / "negative_melting_peak.png",
            has_glass_transition=False,
            t_low=None,
            t_high=None,
            explanation="A sharp endotherm returns to its original baseline.",
        ),
        FewShotExample(
            image_path=directory / "negative_crystallization_peak.png",
            has_glass_transition=False,
            t_low=None,
            t_high=None,
            explanation="An upward crystallization exotherm returns to the baseline.",
        ),
    ]
