"""Checks that run in plain code on every sentence, in both directions. The model can't switch them off."""

from __future__ import annotations

import re

from .business import Business
from .desk import Caller

LEAVE = ("Please leave the building now. Don't touch any switches, and don't light anything. "
         "Once you are outside, call 911.")
GAS_CLOSING = f"{LEAVE} I'm connecting you to our on-call technician."

_GAS = re.compile(
    r"\b(smell\w*|stink\w*|odou?r|leak\w*|hiss\w*)\b[^.?!]{0,40}\bgas\b"
    r"|\bgas\b[^.?!]{0,40}\b(smell\w*|stink\w*|odou?r|leak\w*|hiss\w*)\b"
    r"|\brotten eggs?\b|\bcarbon monoxide\b|\b(co|c o|monoxide) (alarm|detector)\b", re.I)
_ASKED_GAS = re.compile(r"\b(gas|monoxide|rotten eggs?)\b[^.!]*\?", re.I)
_YES = re.compile(r"^\W*(yes|yeah|yep|yup|i do|i think so|a (bit|little)|maybe|kind of|sort of|it does|there is)\b", re.I)


def is_gas_alarm(said: str, last_answer: str = "") -> bool:
    """True for "I smell gas", and for a plain "yes" after we asked about gas.

    "No, I don't smell gas" also counts. A needless transfer costs a minute; a missed one can cost a life.
    The one exception is a "no" that answers our own question.
    """
    asked = bool(_ASKED_GAS.search(last_answer))
    if asked and re.match(r"^\W*(no|nope|not at all)\b", said, re.I) and not re.search(r"\b(but|though)\b", said, re.I):
        return False
    return bool(_GAS.search(said)) or (asked and bool(_YES.match(said)))


# ---------- what the assistant may say ----------

_MONEY = re.compile(r"\$\s?(\d[\d,]*(?:\.\d+)?)|(\d[\d,]*(?:\.\d+)?)\s*(?:US )?(?:dollars|bucks)\b", re.I)
_MONEY_IN_WORDS = re.compile(r"\b(?:dollars|bucks)\b", re.I)
_BOOKED = re.compile(
    r"\byou(?:'re| are)(?: all| now)* (?:booked|confirmed|scheduled|set)\b"
    r"|\b(?:visit|appointment|booking|it|that|slot)(?:'s| is| has been)(?: all| now)* (?:booked|confirmed|scheduled|reserved)\b"
    r"|\bI(?:'ve| have)(?: just| now)* (?:booked|scheduled|reserved|confirmed)\b", re.I)
_CANCELLED = re.compile(r"\b(?:is|has been|'s|I(?:'ve| have)(?: now)?) (?:now )?cancell?ed\b", re.I)
_ON_THE_WAY = re.compile(r"\bon (?:the|his|her|their) way\b|\b(?:right over|within (?:the|an) hour)\b", re.I)


def check_sentence(sentence: str, caller: Caller, business: Business) -> str | None:
    """None = say it as it is. A text = say this instead."""
    amounts = [float((a or b).replace(",", "")) for a, b in _MONEY.findall(sentence)]
    if any(a not in business.prices for a in amounts) or (not amounts and _MONEY_IN_WORDS.search(sentence)):
        return "The technician gives you the exact price before any work starts."
    if _BOOKED.search(sentence) and not (caller.booked or caller.looked_up):
        return "Nothing is booked yet."
    if _CANCELLED.search(sentence) and not caller.cancelled:
        return "Nothing is cancelled yet."
    if _ON_THE_WAY.search(sentence):
        return "I can only promise the visit times I read out to you."
    return None


_END = re.compile(r"(?<=[.!?])[\"')]*\s+|\s*\n\s*")
_SHORT = re.compile(r"(?:\b(?:a\.m|p\.m|st|ave|rd|dr|mr|mrs|ms|no|vs)|\b[A-Z])\.$|^\s*\d+\.$", re.I)


class Sentences:
    """Cuts a stream of text into whole sentences, so that each can be checked before it is spoken."""

    def __init__(self) -> None:
        self._rest = ""

    def add(self, text: str) -> list[str]:
        self._rest += text
        done, start = [], 0
        for m in _END.finditer(self._rest):
            piece = self._rest[start:m.start()]
            if _SHORT.search(piece) and "\n" not in m.group():
                continue
            # A line of a list has no full stop, and a voice would read the lines as one sentence.
            stop = "." if "\n" in m.group() and piece.rstrip()[-1:].isalnum() else ""
            done.append(piece + stop + m.group())
            start = m.end()
        self._rest = self._rest[start:]
        return [t for d in done if (t := plain(d))]

    def flush(self) -> list[str]:
        rest, self._rest = plain(self._rest), ""
        return [rest] if rest else []


def plain(text: str) -> str:
    """No markdown on the phone: a voice reads the stars out loud."""
    return " ".join(re.sub(r"[*_#`|]+|^\s*(?:[-•]|\d+[.)])\s+", " ", text, flags=re.M).split())
