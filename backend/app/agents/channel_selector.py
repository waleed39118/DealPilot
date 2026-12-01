"""
Channel selector: picks the outreach channel deterministically.

Only channels that pass every legal pre-condition (channel policy) and, in sandbox mode,
the recipient allow-list are considered. Preference:
* replies continue on the channel the customer last used, when it is still eligible;
* first contact and follow-ups prefer written channels: email, then WhatsApp (opt-in
  only); voice is used only when nothing written is available; fax only for documents.
No language model is involved, so the choice is explainable and cannot be talked into
an unlawful channel.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from app.compliance.channel_policy import eligible_channels, recipient_for
from app.compliance.sandbox import SandboxGate
from app.domain.models import Channel, Consent, Deal, Prospect

_WRITTEN_PREFERENCE = (Channel.EMAIL, Channel.WHATSAPP, Channel.VOICE)


@dataclass(frozen=True, slots=True)
class ChannelChoice:
    channel: Channel | None
    eligible: tuple[Channel, ...]
    reason: str


def select_channel(
    *,
    prospect: Prospect,
    deal: Deal,
    consents: Sequence[Consent],
    is_suppressed: bool,
    sandbox: SandboxGate,
    at: datetime,
    last_inbound_channel: Channel | None = None,
) -> ChannelChoice:
    legal = eligible_channels(
        prospect=prospect, deal=deal, consents=consents, is_suppressed=is_suppressed, at=at
    )
    usable = tuple(
        channel
        for channel in legal
        if sandbox.check(channel, recipient_for(channel, prospect)) is None
    )
    if not usable:
        return ChannelChoice(None, (), "no lawful channel is available for this contact")
    if last_inbound_channel in usable and last_inbound_channel is not Channel.FAX:
        return ChannelChoice(last_inbound_channel, usable, "continuing on the customer's channel")
    for channel in _WRITTEN_PREFERENCE:
        if channel in usable:
            return ChannelChoice(
                channel, usable, f"{channel.value} is the preferred lawful channel"
            )
    return ChannelChoice(None, usable, "only document channels are available")
