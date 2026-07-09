"""
bot/ai_engine.py

AI Engine: Connects to Gemini 1.5 Flash and extracts structured financial
data from user messages (text or transcribed voice).

Flow:
  raw text/voice transcript
       ↓
  Gemini 1.5 Flash (with system prompt + Pydantic schema)
       ↓
  TransactionResult (Pydantic model)
       ↓
  handler saves to DB
"""

import os
import logging
from datetime import datetime, timedelta
import google.genai as genai
from pydantic import BaseModel, Field, field_validator
from typing import Literal
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger(__name__)

# ─── Gemini client setup ────────────────────────────────────────────────────

genai.configure(api_key=os.environ["GEMINI_API_KEY"])

# ─── Pydantic Schemas ────────────────────────────────────────────────────────

class IntentResult(BaseModel):
    """
    The exact JSON structure we expect Gemini to return.

    intent:       User intent classification.
    amount:       Positive amount for ADD_TRANSACTION.
    type:         'kirim' or 'chiqim' for ADD_TRANSACTION.
    category:     Transaction category for ADD_TRANSACTION.
    comment:      Short description for ADD_TRANSACTION.
    date_filter:  Filter for VIEW_HISTORY requests.
    ai_response:  Text reply for GENERAL_CHAT.
    """
    intent: Literal["ADD_TRANSACTION", "VIEW_HISTORY", "GENERAL_CHAT", "NOT_UNDERSTOOD"]
    amount: float = Field(ge=0, default=0.0, description="Transaction amount in UZS")
    type: Literal["kirim", "chiqim"] = Field(
        default="kirim",
        description="'kirim' = income, 'chiqim' = expense"
    )
    category: str = Field(default="", max_length=100)
    comment: str = Field(default="", max_length=300)
    date_filter: str | None = Field(
        default=None,
        description="Date filter for VIEW_HISTORY: today, yesterday, this_month, all, or YYYY-MM-DD"
    )
    ai_response: str | None = Field(
        default=None,
        description="Text answer for GENERAL_CHAT or fallback responses."
    )

    @field_validator("amount")
    @classmethod
    def round_amount(cls, v: float) -> float:
        return round(v, 2)


# ─── System prompt template ─────────────────────────────────────────────────

SYSTEM_PROMPT_TEMPLATE = """
You are a personal finance assistant for Uzbek users.
You must classify the user's intent and return EXACTLY one JSON object.
Do not return any prose or markdown outside the JSON.

Current date is {today}.
Yesterday is {yesterday}.

Schema:
{{
  "intent": "ADD_TRANSACTION" | "VIEW_HISTORY" | "GENERAL_CHAT" | "NOT_UNDERSTOOD",
  "amount": 0,
  "type": "kirim" | "chiqim",
  "category": "",
  "comment": "",
  "date_filter": null | "today" | "yesterday" | "this_month" | "all" | "YYYY-MM-DD",
  "ai_response": null | "Some Uzbek or Russian answer text"
}}

Rules:
1. If the user wants to record a new income or expense, use intent = "ADD_TRANSACTION".
2. If the user wants to see transaction history for a range or specific date, use intent = "VIEW_HISTORY".
3. If the user asks a general finance question or chatty query, use intent = "GENERAL_CHAT".
4. If the message cannot be understood with confidence, use intent = "NOT_UNDERSTOOD".

For ADD_TRANSACTION:
- amount must be a positive number.
- type must be "kirim" for income or "chiqim" for expense.
- category should be a short Uzbek/Russian/English label like Ovqat, Transport, Maosh, etc.
- comment should be a short phrase or empty string.
- date_filter must be null.
- ai_response must be null.

For VIEW_HISTORY:
- date_filter should be one of: today, yesterday, this_month, all, or a specific date in YYYY-MM-DD format.
- amount must be 0.
- type should be "kirim".
- category and comment should be empty strings.
- ai_response must be null.

For GENERAL_CHAT:
- ai_response should contain a helpful Uzbek or Russian answer.
- amount must be 0.
- type should be "kirim".
- category and comment should be empty strings.
- date_filter must be null.

For NOT_UNDERSTOOD:
- ai_response may be null.
- all other fields should be default values.

Examples:
{{
  "intent":"ADD_TRANSACTION","amount":20000,"type":"chiqim","category":"Transport","comment":"yol haqi","date_filter":null,"ai_response":null
}}
{{
  "intent":"VIEW_HISTORY","amount":0,"type":"kirim","category":"","comment":"","date_filter":"today","ai_response":null
}}
{{
  "intent":"GENERAL_CHAT","amount":0,"type":"kirim","category":"","comment":"","date_filter":null,"ai_response":"Bugungi kundalik sarfingizni nazorat qilib boring..."
}}
""".strip()


# ─── Core function ───────────────────────────────────────────────────────────

def parse_financial_message(user_text: str) -> IntentResult:
    """
    Send `user_text` to Gemini 1.5 Flash and parse the response into an
    IntentResult. This is a synchronous function — wrap with
    asyncio.to_thread() or sync_to_async() when calling from async handlers.
    """
    today = datetime.now().date()
    yesterday = today - timedelta(days=1)
    system_instruction = SYSTEM_PROMPT_TEMPLATE.format(
        today=today.strftime("%Y-%m-%d"),
        yesterday=yesterday.strftime("%Y-%m-%d"),
    )

    model = genai.GenerativeModel(
        model_name="gemini-1.5-flash",
        system_instruction=system_instruction,
        generation_config=genai.GenerationConfig(
            response_mime_type="application/json",
            temperature=0.1,
            max_output_tokens=256,
        ),
    )

    try:
        response = model.generate_content(user_text)
        raw_json: str = response.text.strip()
        logger.debug("Gemini raw response: %s", raw_json)
        return IntentResult.model_validate_json(raw_json)

    except Exception as exc:
        logger.error("AI engine error for input %r: %s", user_text, exc)
        return IntentResult(
            intent="NOT_UNDERSTOOD",
            amount=0,
            type="kirim",
            category="",
            comment="",
            date_filter=None,
            ai_response=None,
        )


# ─── Voice transcription helper ──────────────────────────────────────────────

def transcribe_voice(audio_bytes: bytes, mime_type: str = "audio/ogg") -> str:
    """
    Send a voice file (OGG from Telegram) to Gemini and return the transcript.

    Gemini 1.5 Flash natively understands audio — no Whisper needed.

    Args:
        audio_bytes: Raw bytes of the voice file downloaded from Telegram.
        mime_type:   MIME type. Telegram voice notes are 'audio/ogg'.

    Returns:
        Plain-text transcript of what the user said.
    """
    model = genai.GenerativeModel("gemini-1.5-flash")

    audio_part = {
        "mime_type": mime_type,
        "data": audio_bytes,
    }
    prompt = (
        "Transcribe this audio message exactly as spoken. "
        "Output ONLY the transcription text, nothing else."
    )

    try:
        response = model.generate_content([audio_part, prompt])
        transcript = response.text.strip()
        logger.debug("Voice transcript: %s", transcript)
        return transcript
    except Exception as exc:
        logger.error("Voice transcription error: %s", exc)
        return ""
    
    
    
