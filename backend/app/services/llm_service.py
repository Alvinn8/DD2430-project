# app/services/llm_service.py
import asyncio
import base64
import io
import json
import math
import tempfile
from dataclasses import dataclass
from os import path
from pathlib import Path
from typing import Any, AsyncGenerator, List, Optional
import google.genai
import pandas as pd
from langchain.agents import create_agent
from langchain.chat_models import init_chat_model
from langchain.messages import (
    HumanMessage,
    AIMessage,
    SystemMessage,
    ToolMessage,
    AnyMessage,
)
from app.config import settings
from app.models import ImageInput
from app.services.llm_metadata import (
    CRITICAL_HEADER_FIELDS,
    extract_missing_with_llm,
)
from app.services.llm_tools import TOOLS, SessionContext
from app.services.metadata_extractor import parse_dsc_header_and_text

basepath = path.dirname(__file__)
with open(
    path.join(basepath, "..", "..", "prompts", "main.md"), "r", encoding="utf-8"
) as f:
    SYSTEM_PROMPT = f.read()


def _is_positive_finite(value: Any) -> bool:
    try:
        numeric_value = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(numeric_value) and numeric_value > 0


def _missing_critical_header_fields(metadata: dict[str, Any]) -> list[str]:
    missing = []
    sample_mass = metadata.get("sample_mass_mg")
    if sample_mass is None and metadata.get("sample_mass_unit") in ("mg", "g", "ug"):
        sample_mass = metadata.get("sample_mass_value", metadata.get("sample_mass"))
    if not _is_positive_finite(sample_mass):
        missing.append("sample_mass")
    heating_rate = metadata.get("heating_rate_C_per_min")
    if heating_rate is None and metadata.get("heating_rate_unit") in (
        "C/min",
        "K/min",
        "C/s",
        "K/s",
    ):
        heating_rate = metadata.get("heating_rate")
    if not _is_positive_finite(heating_rate):
        missing.append("heating_rate")
    if metadata.get("endothermic_direction") not in ("up", "down"):
        missing.append("endothermic_direction")
    return [field for field in CRITICAL_HEADER_FIELDS if field in missing]


def _merge_llm_header_fields(
    metadata: dict[str, Any], fields: dict[str, Any]
) -> None:
    mass_value = fields.get("sample_mass_value")
    mass_unit = fields.get("sample_mass_unit")
    if mass_value is not None and mass_unit is not None:
        mass_mg = float(mass_value) * {"mg": 1, "g": 1000, "ug": 0.001}[mass_unit]
        if _is_positive_finite(mass_mg):
            metadata.update(
                {
                    "sample_mass_value": mass_value,
                    "sample_mass_unit": mass_unit,
                    "sample_mass_mg": mass_mg,
                }
            )

    rate_value = fields.get("heating_rate_value")
    rate_unit = fields.get("heating_rate_unit")
    if rate_value is not None and rate_unit is not None:
        rate_c_per_min = float(rate_value) * (60 if rate_unit.endswith("/s") else 1)
        if _is_positive_finite(rate_c_per_min):
            metadata.update(
                {
                    "heating_rate_value": rate_c_per_min,
                    "heating_rate_unit": "C/min",
                    "heating_rate_C_per_min": rate_c_per_min,
                }
            )

    direction = fields.get("endothermic_direction")
    if direction in ("up", "down"):
        metadata["endothermic_direction"] = direction


class LLMService:
    def __init__(self):
        # Initializes using Application Default Credentials or GCP_PROJECT_ID.
        # LangChain has no API for listing models :(
        # Use Google GenAI directly
        self.client = google.genai.Client(
            vertexai=True,
            project=settings.GCP_PROJECT_ID,
            location=settings.GCP_LOCATION,
        )
        self._agents: dict[str, object] = {}
        self._sessions: dict[str, LLMSession] = {}

    def get_session(self, session_id: str) -> "LLMSession":
        """Return the session with the given id, creating it if it does not exist."""
        if session_id not in self._sessions:
            self._sessions[session_id] = LLMSession(self, session_id)
        return self._sessions[session_id]

    def get_agent(self, model: str):
        """Return a cached tool-calling agent for the given model name."""
        if model not in self._agents:
            chat_model = init_chat_model(
                model,
                model_provider="google_genai",
                vertexai=True,
                project=settings.GCP_PROJECT_ID,
                location=settings.GCP_LOCATION,
            )
            self._agents[model] = create_agent(
                model=chat_model, tools=TOOLS, context_schema=SessionContext
            )
        return self._agents[model]

    async def list_models(self) -> list[str]:
        """Return model names available through the configured Vertex project."""
        loop = asyncio.get_running_loop()
        excluded_model_tokens = (
            "embedding",
            "segmentation",
            "tts",
            "live",
            "audio",
        )

        def get_models() -> list[str]:
            models: list[str] = []
            for model in self.client.models.list():
                if model.name is None:
                    continue

                model_name = model.name.lower()
                if any(token in model_name for token in excluded_model_tokens):
                    continue

                supported_actions = model.supported_actions or []
                if supported_actions:
                    if "generateContent" not in supported_actions:
                        continue

                models.append(model.name)

            return models

        return await loop.run_in_executor(None, get_models)


def _event(event_type: str, **fields) -> str:
    """Encode a stream event as one line of JSON."""
    return json.dumps({"type": event_type, **fields}) + "\n"


def _tool_result_content(message: ToolMessage) -> tuple[str, list[str]]:
    """Extract text and image data from a tool result."""
    if isinstance(message.content, str):
        return message.content, []

    texts: list[str] = []
    images: list[str] = []
    for block in message.content:
        if isinstance(block, str):
            texts.append(block)
        elif block.get("type") == "text":
            texts.append(block["text"])
        elif block.get("type") == "image" and "base64" in block:
            images.append(f"data:{block['mime_type']};base64,{block['base64']}")
    return "\n".join(texts), images


def _tool_result_event(message: ToolMessage) -> str:
    """Encode a tool result, splitting its content into text and images."""
    text, images = _tool_result_content(message)
    return _event("tool_result", id=message.tool_call_id, text=text, images=images)


@dataclass
class _AgentStreamState:
    """Track a single agent run while forwarding its stream events."""

    messages: list[AnyMessage]
    seen: int
    last_tool_message: ToolMessage | None = None
    assistant_text_after_tool: str = ""


def _final_tool_response(state: _AgentStreamState) -> str:
    """Return final assistant text or tool output if the agent stopped after a tool."""
    if state.last_tool_message is None or state.assistant_text_after_tool.strip():
        return ""

    last_tool_index = max(
        index
        for index, message in enumerate(state.messages)
        if isinstance(message, ToolMessage)
    )
    final_response = next(
        (
            message.text
            for message in reversed(state.messages[last_tool_index + 1 :])
            if isinstance(message, AIMessage) and not message.tool_calls
        ),
        "",
    )
    if final_response.strip():
        return final_response
    return _tool_result_content(state.last_tool_message)[0]


async def _stream_agent_events(
    agent: Any, state: _AgentStreamState, context: SessionContext
) -> AsyncGenerator[str, None]:
    """Forward model and tool events, ensuring a tool result is user-visible."""
    async for mode, data in agent.astream(
        {"messages": state.messages},
        context=context,
        stream_mode=["messages", "values"],
    ):
        if mode == "messages":
            chunk, _ = data
            if isinstance(chunk, AIMessage) and chunk.text:
                if state.last_tool_message is not None:
                    state.assistant_text_after_tool += chunk.text
                yield _event("text", text=chunk.text)
        else:
            state.messages = data["messages"]
            for message in state.messages[state.seen :]:
                if isinstance(message, AIMessage):
                    for call in message.tool_calls:
                        yield _event(
                            "tool_call",
                            id=call["id"],
                            name=call["name"],
                            args=call["args"],
                        )
                elif isinstance(message, ToolMessage):
                    state.last_tool_message = message
                    state.assistant_text_after_tool = ""
                    yield _tool_result_event(message)
            state.seen = len(state.messages)

    final_response = _final_tool_response(state)
    if final_response:
        yield _event("text", text=final_response)


class LLMSession:
    def __init__(self, service: LLMService, session_id: str):
        self._service = service
        self._upload_dir = Path(tempfile.mkdtemp(prefix="dd2430-session-"))
        # State that tools can read and update, such as the current DSC file
        self.context = SessionContext(
            session_id=session_id, upload_dir=self._upload_dir
        )
        self.messages: list[AnyMessage] = [SystemMessage(content=SYSTEM_PROMPT)]
        self._lock = asyncio.Lock()

    async def register_uploaded_file(self, filename: str, data: bytes) -> str:
        """Persist an uploaded file and make it available to the analysis tools."""
        safe_name = Path(filename).name or "uploaded-file"
        if safe_name.endswith("_metadata.csv"):
            metadata_frame = pd.read_csv(io.BytesIO(data))
            if metadata_frame.empty:
                raise ValueError(f"Metadata file '{safe_name}' is empty.")
            data_name = safe_name.removesuffix("_metadata.csv") + ".csv"
            metadata = metadata_frame.iloc[0].to_dict()
            self.context.metadata_by_file.setdefault(data_name, {}).update(
                {str(key): value for key, value in metadata.items()}
            )
            return safe_name

        destination = self._upload_dir / safe_name
        suffix = 1
        while destination.exists():
            destination = (
                self._upload_dir
                / f"{Path(safe_name).stem}-{suffix}{Path(safe_name).suffix}"
            )
            suffix += 1

        destination.write_bytes(data)
        extracted, header_text = parse_dsc_header_and_text(data, destination.name)
        extracted.update(self.context.metadata_by_file.get(destination.name, {}))
        missing = _missing_critical_header_fields(extracted)
        if missing:
            llm_fields = await extract_missing_with_llm(header_text, missing)
            _merge_llm_header_fields(extracted, llm_fields)
        self.context.metadata_by_file[destination.name] = extracted
        self.context.dsc_files_available.append(destination.name)
        self.context.current_dsc_file = destination.name
        return destination.name

    def remove_uploaded_file(self, filename: str) -> None:
        """Remove an uploaded file from this session's analysis context."""
        name = Path(filename).name
        (self._upload_dir / name).unlink(missing_ok=True)
        if name in self.context.dsc_files_available:
            self.context.dsc_files_available.remove(name)
        self.context.metadata_by_file.pop(name, None)
        if self.context.current_dsc_file == name:
            self.context.current_dsc_file = None

    async def stream_chat_response(
        self,
        prompt: str,
        model: str | None = settings.DEFAULT_MODEL,
        images: Optional[List[ImageInput]] = None,
    ) -> AsyncGenerator[str, None]:
        """
        Sends a message and yields the response as lines of JSON, one per event:
        - {"type": "text", "text": ...}: a chunk of the model's reply
        - {"type": "tool_call", "id": ..., "name": ..., "args": {...}}: a tool is called
        - {"type": "tool_result", "id": ..., "text": ..., "images": [data URLs]}: its result
        """

        content: list[str | dict] = [{"type": "text", "text": prompt}]

        if images:
            for img in images:
                content.append(
                    {
                        "type": "image",
                        "base64": base64.b64encode(img.data).decode("ascii"),
                        "mime_type": img.mime_type,
                    }
                )

        agent = self._service.get_agent(model if model else settings.DEFAULT_MODEL)

        async with self._lock:
            messages = [*self.messages, HumanMessage(content=content)]
            state = _AgentStreamState(messages=messages, seen=len(messages))
            async for event in _stream_agent_events(agent, state, self.context):
                yield event
            self.messages = state.messages
