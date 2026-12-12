from __future__ import annotations

import logging
from decimal import Decimal
from typing import Literal, Optional

from pydantic import BaseModel

from app.services.llm_provider import get_chat_model

log = logging.getLogger(__name__)

MAX_HEADER_CHARS = 8000
CRITICAL_HEADER_FIELDS = ("sample_mass", "heating_rate", "endothermic_direction")

PROMPT = """You read the header of a DSC (differential scanning calorimetry) export file.
Copy values that are explicitly written in the header. Never guess, never infer from
typical values, never calculate. If a value is not written, return null.

Rules:
- endothermic_direction: only if the header says which way endothermic peaks point
  ("endo up", "exo down", "endothermic peaks point down"). "exo up" means endotherm "down".
- Keep the units exactly as written (mass: mg, g or ug; heating rate: C/min, K/min, K/s).
- sample_mass is the sample weight, not the pan weight.

Header:
---
{header}
---"""


class LLMHeaderFields(BaseModel):
    sample_name: Optional[str] = None
    sample_mass_value: Optional[Decimal] = None
    sample_mass_unit: Optional[Literal["mg", "g", "ug"]] = None
    heating_rate_value: Optional[Decimal] = None
    heating_rate_unit: Optional[Literal["C/min", "K/min", "K/s", "C/s"]] = None
    endothermic_direction: Optional[Literal["up", "down"]] = None
    crucible_type: Optional[str] = None
    purge_gas: Optional[str] = None


def _blank(header_text: str) -> bool:
    return len(header_text.strip()) < 20


async def _call_model(header_text: str, model: str | None) -> LLMHeaderFields:
    extractor = get_chat_model(model, temperature=0).with_structured_output(
        LLMHeaderFields
    )
    response = await extractor.ainvoke(
        PROMPT.format(header=header_text[:MAX_HEADER_CHARS])
    )
    if response is None:
        raise RuntimeError("LLM returned no response")
    if isinstance(response, LLMHeaderFields):
        return response
    return LLMHeaderFields.model_validate(response)


async def extract_missing_with_llm(
    header_text: str, missing: list[str], model: str | None = None
) -> dict:
    """Return values for fields in ``missing`` only, or {} when nothing can be found.

    ``missing`` contains names from ``CRITICAL_HEADER_FIELDS``. A model failure is
    logged and returns no values so ingestion can continue and the assistant can ask.
    """
    if not missing or _blank(header_text):
        return {}
    try:
        fields = await _call_model(header_text, model)
    # Errors differ by provider (auth, network, timeouts, invalid output). Any of
    # them only means the header could not be read, so the upload goes on.
    except Exception:  # pylint: disable=broad-exception-caught
        log.exception("LLM header extraction failed")
        return {}

    wanted = {
        "sample_mass": ("sample_mass_value", "sample_mass_unit"),
        "heating_rate": ("heating_rate_value", "heating_rate_unit"),
        "endothermic_direction": ("endothermic_direction",),
    }
    result: dict = {}
    for name in missing:
        for key in wanted.get(name, ()):
            value = getattr(fields, key)
            if value is not None:
                result[key] = value

    for key in ("sample_mass_value", "heating_rate_value"):
        value = result.get(key)
        if value is not None and value <= 0:
            del result[key]

    # a value without its unit is not usable: unit and value stand or fall together
    for value_key, unit_key in (
        ("sample_mass_value", "sample_mass_unit"),
        ("heating_rate_value", "heating_rate_unit"),
    ):
        if value_key in result and unit_key not in result:
            del result[value_key]
    return result
