import os
from anchor.llm import create_resilient_llm
from pathlib import Path

from dotenv import load_dotenv


load_dotenv(Path(__file__).resolve().parents[3] / ".env")

DEFAULT_LLM = "groq:openai/gpt-oss-120b"
LLM = os.getenv("ANCHOR_LLM") or DEFAULT_LLM

# Backward-compatible alias for existing consumers.
OLLAMA_LLM = LLM
LLM = create_resilient_llm(LLM)
OLLAMA_LLM = LLM
