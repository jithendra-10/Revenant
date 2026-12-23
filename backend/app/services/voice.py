"""Hinglish voice message generation (spec 12.4 / FR-12).

Operator-review only in the MVP: audio is generated and stored for
in-dashboard playback, never dialled automatically.
"""
import logging
import os
import tempfile

from app.config import get_settings
from app.db.models import RecoveryCase
from app.domain.money import format_money
from app.services.email import hours_left

logger = logging.getLogger(__name__)

_TEMPLATE = (
    "Namaste {customer_name}! Yeh {merchant_name} ki taraf se ek zaroori sandesh hai. "
    "Aapka {amount} ka payment abhi tak complete nahi hua hai. "
    "Payment karne ke liye, please is link pe click karein: {short_link}. "
    "{expiry}"
    "Koi pareshani ho toh {support_phone} pe call karein. Bahut Dhanyavaad!"
)


class VoiceTemplateError(Exception):
    pass


def render_script(
    *,
    customer_name: str | None,
    merchant_name: str,
    amount_formatted: str,
    short_link: str,
    expiry_hours: int | None,
    support_phone: str,
) -> str:
    if not customer_name:
        raise VoiceTemplateError("customer_name is required to render the Hinglish voice script")
    return _TEMPLATE.format(
        customer_name=customer_name,
        merchant_name=merchant_name,
        amount=amount_formatted,
        short_link=short_link,
        expiry=f"Yeh link {expiry_hours} ghante mein expire ho jaega. " if expiry_hours else "",
        support_phone=support_phone,
    )


def generate_voice_message(case: RecoveryCase, *, link_url: str, expires_at: int | None) -> dict:
    amount_formatted = format_money(case.amount, case.currency).replace("₹", "Rs ")
    script = render_script(
        customer_name=case.customer_id or "Customer",
        merchant_name="Revenant Merchant",
        amount_formatted=amount_formatted,
        short_link=link_url,
        expiry_hours=hours_left(expires_at),
        support_phone="support",
    )

    audio_path = None
    status = "simulated"
    if get_settings().tts_provider == "gtts":
        try:
            from gtts import gTTS

            tts = gTTS(text=script, lang="hi", slow=False)
            fd, audio_path = tempfile.mkstemp(prefix=f"voice_{case.id}_", suffix=".mp3")
            os.close(fd)
            tts.save(audio_path)
            status = "generated"
        except Exception:  # noqa: BLE001 - TTS failure must not block the case
            logger.exception("TTS generation failed for case %s; script still recorded", case.id)

    return {"script": script, "audio_path": audio_path, "status": status}
