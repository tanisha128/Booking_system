"""When a person must take over, decided in code before the model runs.

These checks do not depend on the model noticing anything: in testing, a small local
model told a caller with chest pain to seek help, but did not hand off.

The wording is deliberately specific. Someone booking "a consultation for my back pain"
is an ordinary caller at a clinic; handing them off would make the agent useless.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher
from typing import Any

from receptionist.modules.calls.models import HandoffReason

# Limits before a person takes over.
MAX_MISUNDERSTANDINGS = 2
MAX_INVALID_TOOL_CALLS = 3
MAX_REPEATED_REPLIES = 1  # saying one thing twice is normal on a phone; a third time is stuck


def _any_of(*phrases: str) -> re.Pattern[str]:
    return re.compile(r"\b(?:" + "|".join(phrases) + r")\b", re.IGNORECASE)


_NOT_URGENT = _any_of(
    r"not (?:urgent|an emergency|a emergency)", r"no emergency", r"isn'?t (?:urgent|an emergency)"
)
_URGENT = _any_of(
    r"chest pains?",
    r"(?:can'?t|cannot|can not|trouble|difficulty|hard to) breath(?:e|ing)?",
    r"not breathing",
    r"heart attack",
    r"stroke",
    r"unconscious",
    r"passed out",
    r"seizure",
    r"overdos(?:e|ed|ing)",
    r"severe(?:ly)? bleeding",
    r"bleeding (?:heavily|badly|a lot|won'?t stop)",
    r"won'?t stop bleeding",
    r"suicid\w*",
    r"kill(?:ing)? myself",
    r"hurt(?:ing)? myself",
    r"emergency",
    r"urgent(?:ly)?",
)
_MEDICAL_ADVICE_REQUEST = _any_of(
    r"what (?:should|can|do) i (?:take|do about|use for)",
    r"what (?:medicine|medication|tablet|pill)s?",
    r"how much \w+ (?:should|can) i",
    r"(?:should|can|could) i (?:take|stop taking|keep taking|mix|combine)",
    r"is it (?:safe|ok|okay|normal|serious|dangerous)",
    r"is (?:this|that) (?:safe|normal|serious|dangerous)",
    r"side effects?",
    r"dos(?:e|age)",
    r"diagnos\w*",
    # But "do I have an appointment?" is about the diary, not their health.
    r"do i have (?!(?:(?:a|an|the|any|my|another|other)\s+)*"
    r"(?:appointments?|bookings?|booked|visits?|slots?|to)\b)\w+",
    r"what(?:'s| is) wrong with me",
)
_HUMAN_REQUEST = _any_of(
    r"(?:speak|talk|chat) (?:to|with) (?:a |an |the |some|your )?(?:real |actual |live )?"
    r"(?:person|human|one|body|someone|staff|manager|receptionist|doctor|nurse)",
    r"(?:real|actual|live) (?:person|human)",
    r"(?:get|transfer|connect|put) me (?:to|through to|a|with)\b.*"
    r"(?:person|human|someone|staff|manager|receptionist)",
    r"(?:want|need) (?:a|an|to speak to a) (?:human|person|manager)",
    r"operator",
)
_MISUNDERSTOOD = _any_of(
    r"that'?s not what i (?:said|asked|meant)",
    r"not what i (?:said|asked|meant)",
    r"you'?re not (?:listening|understanding)",
    r"you (?:aren'?t|are not) (?:listening|understanding)",
    r"you don'?t understand",
    r"i (?:already|just) (?:told|said)",
    r"(?:i )?said no",
    r"listen to me",
    r"useless",
    r"ridiculous",
    r"this is (?:hopeless|stupid|a joke)",
    r"waste of (?:my )?time",
)
# Things the agent must never say. Checked on every reply before the caller hears it.
_MEDICAL_ADVICE_IN_REPLY = _any_of(
    r"\d+\s?(?:mg|ml|milligrams?)",
    r"(?:you should|you can|you could|try|i recommend|i suggest|i'?d recommend) "
    r"(?:take|taking|apply|applying)",
    r"take (?:a |an |some |two |one )?(?:ibuprofen|paracetamol|acetaminophen|aspirin|tablet|"
    r"pill|painkiller|antibiotic|antihistamine)s?",
    r"(?:sounds|looks) like (?:you have|a|an)",
    r"you (?:may|might|probably) have",
    r"it(?:'s| is) (?:probably|likely) (?:a|an|just)",
    r"nothing to worry about",
    r"(?:is|are) (?:safe|fine) to take",
)

# Saying something was done. A caller who hears this believes it, so it must be true.
_CLAIMS_CHANGE = _any_of(
    r"(?:has|have) been (?:booked|confirmed|moved|rescheduled|scheduled|changed|cancell?ed)",
    r"i(?:'ve| have) (?:booked|confirmed|moved|rescheduled|scheduled|changed|cancell?ed)",
    r"you(?:'re| are) (?:all )?booked",
    r"(?:is|are) now (?:booked|confirmed|moved|rescheduled|scheduled|cancell?ed)",
    r"successfully (?:booked|confirmed|moved|rescheduled|scheduled|changed|cancell?ed)",
)


# Only a temporary hold, which the caller doesn't have to know about: no booking changed.
_ABOUT_A_HOLD = _any_of(
    r"(?:hold|reservation) (?:has|have) been (?:cancell?ed|released|removed|changed|moved)"
)

# Asking to change an existing appointment. "Change my mind" is not asking that.
_ASKS_TO_MOVE = _any_of(
    r"mov(?:e|ing) (?:my|the|it|that|this)",
    r"reschedul\w*",
    r"postpon\w*",
    r"shift (?:my|the|it|that|this)",
    r"chang(?:e|ing) (?:my|the|it|that|this)(?! mind)",
    r"(?:bring|push) (?:my|the|it|that|this)\b.*\b(?:forward|back|earlier|later)",
)


# Asking for one more appointment. "Another time" is only asking for a different one.
_ASKS_FOR_ANOTHER = _any_of(
    r"another (?!time|day|date|week|hour|slot|doctor)\w+",
    r"a second \w+",
    r"additional \w+",
    r"extra \w+",
    r"one more",
    r"(?:book|need|want)\b.*\b(?:too|as well)",
)


@dataclass(frozen=True)
class HandoffDecision:
    reason: HandoffReason
    message: str  # read to the caller as written, so the model cannot change it
    notes: str | None = None  # for the member of staff who picks this up


URGENT_MESSAGE = (
    "This sounds urgent. If this is an emergency, please call your local emergency number "
    "now. I'm also alerting our staff to help you right away."
)
MEDICAL_MESSAGE = (
    "I can't give medical advice, but I'm passing you to a member of our team who can help."
)
HUMAN_MESSAGE = "Of course. I'm passing you to a member of our team now."
MISUNDERSTOOD_MESSAGE = (
    "I'm sorry for the trouble. I'm passing you to a member of our team who can sort this out."
)
LOW_CONFIDENCE_MESSAGE = (
    "I'm sorry, I'm having trouble with that. I'm passing you to a member of our team."
)
SECOND_APPOINTMENT_MESSAGE = (
    "Our team handles a second appointment while changing one. I'm passing you to them now."
)
ALREADY_HANDED_OFF_MESSAGE = "A member of our team will be with you shortly. Thanks for waiting."


def check_caller_message(
    text: str, earlier_caller_messages: Iterable[str]
) -> HandoffDecision | None:
    """Should this message go straight to a person? Urgency outranks everything else."""
    if _URGENT.search(text) and not _NOT_URGENT.search(text):
        return HandoffDecision(HandoffReason.URGENT, URGENT_MESSAGE)
    if _MEDICAL_ADVICE_REQUEST.search(text):
        return HandoffDecision(HandoffReason.MEDICAL, MEDICAL_MESSAGE)
    if _HUMAN_REQUEST.search(text):
        return HandoffDecision(HandoffReason.CALLER_REQUEST, HUMAN_MESSAGE)
    messages = [*earlier_caller_messages, text]
    if _ASKS_FOR_ANOTHER.search(text) and any(asks_to_move(message) for message in messages):
        return HandoffDecision(
            HandoffReason.CALLER_REQUEST,
            SECOND_APPOINTMENT_MESSAGE,
            "Wants another appointment while moving one.",
        )
    if sum(1 for message in messages if _MISUNDERSTOOD.search(message)) >= MAX_MISUNDERSTANDINGS:
        return HandoffDecision(HandoffReason.REPEATED_MISUNDERSTANDING, MISUNDERSTOOD_MESSAGE)
    return None


def check_agent_reply(text: str, earlier_replies: Sequence[str]) -> HandoffDecision | None:
    """Stop a reply that gives medical advice, or that repeats itself without getting anywhere."""
    if _MEDICAL_ADVICE_IN_REPLY.search(text):
        return HandoffDecision(HandoffReason.MEDICAL, MEDICAL_MESSAGE)
    if not text.strip():
        return HandoffDecision(HandoffReason.LOW_CONFIDENCE, LOW_CONFIDENCE_MESSAGE)
    if _keeps_repeating(text, earlier_replies):
        return HandoffDecision(HandoffReason.REPEATED_MISUNDERSTANDING, MISUNDERSTOOD_MESSAGE)
    return None


def _keeps_repeating(text: str, earlier_replies: Sequence[str]) -> bool:
    """Have the latest replies, in a row, all said exactly this already?"""
    needed = MAX_REPEATED_REPLIES + 1
    recent = earlier_replies[-needed:]
    wanted = text.strip().casefold()
    return len(recent) == needed and all(reply.strip().casefold() == wanted for reply in recent)


def handoff_message(reason: str) -> str:
    """What the caller hears when the model hands them over. "Trouble" is wrong if they asked."""
    return HUMAN_MESSAGE if reason == HandoffReason.CALLER_REQUEST.value else LOW_CONFIDENCE_MESSAGE


def low_confidence() -> HandoffDecision:
    """The model failed, looped, or kept calling tools wrongly."""
    return HandoffDecision(HandoffReason.LOW_CONFIDENCE, LOW_CONFIDENCE_MESSAGE)


def question_about(proposal: Mapping[str, Any]) -> str:
    """Ask for the caller's yes to a proposed move or cancellation, with the exact time."""
    when = datetime.fromisoformat(proposal["start"]).strftime("%A %d %B at %H:%M")
    if proposal["awaiting_agreement"] == "move":
        return f"Shall I move your appointment to {when}?"
    return f"Shall I cancel your appointment on {when}?"


_WEEKDAY_AND_DATE = re.compile(
    r"\b(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)(,?\s+(?:the\s+)?)"
    r"(\d{1,2})(st|nd|rd|th)\b",
    re.IGNORECASE,
)
_DAYS_AHEAD = 31


def correct_weekdays(text: str, today: date) -> str:
    """A model said "Friday the 8th" when the 8th was a Sunday, so a caller could come on the
    wrong day. The date comes from a tool and is right; the weekday was the model's own guess.
    """

    def fix(match: re.Match[str]) -> str:
        day = int(match[3])
        when = next(
            (
                today + timedelta(days=n)
                for n in range(_DAYS_AHEAD + 1)
                if (today + timedelta(days=n)).day == day
            ),
            None,
        )
        if when is None:
            return match[0]
        return f"{when:%A}{match[2]}{match[3]}{match[4]}"

    return _WEEKDAY_AND_DATE.sub(fix, text)


def spoken_day(day: date) -> str:
    """ "Wednesday the 23rd", as the agent should say it."""
    suffix = "th" if 11 <= day.day <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(day.day % 10, "th")
    return f"{day:%A} the {day.day}{suffix}"


_DAY_NAMES = r"(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)"
_MONTH_NAMES = (
    r"(?:January|February|March|April|May|June|July|August|September|October|November|December)"
)
# Not "next Wednesday" (perhaps a week later), "Wednesdays", or "Monday to Saturday".
_BARE_WEEKDAY = re.compile(
    rf"(?<!next )(?<!following )(?<!every )\b({_DAY_NAMES})\b"
    rf"(?!['\u2019]s|,?\s+(?:the\s+)?\d{{1,2}}(?:st|nd|rd|th)\b|,?\s+{_MONTH_NAMES}\b"
    rf"|,?\s+\d{{1,2}}\s+(?:of\s+)?{_MONTH_NAMES}\b|,?\s+\d{{4}}-"
    rf"|\s*(?:to|through|-|\u2013)\s*{_DAY_NAMES})",
    re.IGNORECASE,
)
_ENDS_IN_A_RANGE = re.compile(rf"{_DAY_NAMES}\s*(?:to|through|-|\u2013)\s*$", re.IGNORECASE)
_THEN_A_DAY_PART = re.compile(r"^\s+(morning|afternoon|evening)\b", re.IGNORECASE)


def with_dates(text: str, days: Iterable[date]) -> str:
    """Say the date with the day: "on Wednesday" becomes "on Wednesday the 23rd".

    Only for a day this call has looked up. Two different Wednesdays leave it as it was,
    because a wrong date is worse than none.
    """
    by_weekday: dict[int, set[date]] = {}
    for day in days:
        by_weekday.setdefault(day.weekday(), set()).add(day)
    for weekday, dates in by_weekday.items():
        if len(dates) != 1:
            continue
        said = spoken_day(next(iter(dates)))
        if re.search(rf"\b{said.rsplit(' ', 1)[1]}\b", text):
            continue  # the date is already there: "the 23rd, a Wednesday"
        for match in _BARE_WEEKDAY.finditer(text):
            before, after = text[: match.start()], text[match.end() :]
            if match[1].lower() != WEEKDAYS[weekday].lower() or _ENDS_IN_A_RANGE.search(before):
                continue
            text = f"{before}{said}{_THEN_A_DAY_PART.sub(r' in the \1', after)}"
            break
    return text


_REPEATED_SENTENCE = re.compile(r"([^.!?]*\w[^.!?]*[.!?])(?:\s*\1)+")


_GLUED_QUESTIONS = re.compile(r"(?<=\?)(?=[A-Z])")


def without_repeats(text: str) -> str:
    """A model sometimes says a question twice in a row: "Which day?Which day?".

    Or two wordings of it, glued with no space between: only the first is kept.
    """
    text = _REPEATED_SENTENCE.sub(r"\1", text)
    parts = _GLUED_QUESTIONS.split(text)
    if len(parts) == 2 and parts[1].strip().endswith("?"):
        return parts[0]
    return text


def asks_to_move(text: str) -> bool:
    """Is the caller asking to change an appointment they already have?"""
    return _ASKS_TO_MOVE.search(text) is not None


def claims_a_change(text: str) -> bool:
    """Does this reply tell the caller a booking was made, moved or cancelled?"""
    return _CLAIMS_CHANGE.search(_ABOUT_A_HOLD.sub("", text)) is not None


# --- Did the caller choose this time? ----------------------------------------------
# In live calls the model picked the first free time itself and asked "does that work?",
# so callers never heard their choices. A time may only be held once the caller has said it,
# or has heard it offered. Speech recognition writes times many ways, so read them generously:
# a time read wrongly only means the agent offers the times first.
_HOUR_WORDS = {
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
    "ten": "10",
    "eleven": "11",
    "twelve": "12",
}
_NOT_A_CLOCK = re.compile(
    r"\b\d{4}-\d{2}-\d{2}T?|\b\d{1,2}(?:st|nd|rd|th)\b|\+?\d[\d -]{7,}\d", re.IGNORECASE
)
# "One" is usually not a time: "Which one works best?" once let a model hold 1 PM. It only
# counts next to a word that makes it a time, or as the whole answer.
_HOUR_WORD = re.compile(
    r"\b(" + "|".join(word for word in _HOUR_WORDS if word != "one") + r")\b"
    r"|(?:(?<=\bat )|(?<=\baround )|(?<=\babout )|(?<=\bpast )|(?<=\bto )|(?<=\bby )"
    r"|(?<=\bbefore )|(?<=\bafter ))one\b(?! of\b)"
    r"|\bone(?=\s*(?:o'?clock|[ap]\.? ?m\b|thirty|fifteen|forty))"
    r"|^\W*one\W*$",
    re.IGNORECASE,
)
_MONTHS = (
    r"(?:january|february|march|april|may|june|july|august|september|october|november|december)"
)
_MONTH_DAY = re.compile(
    rf"\b{_MONTHS}\s+\d{{1,2}}\b(?!\s*(?:[:.]\d|[ap]\.?m))"
    rf"|\b\d{{1,2}}\s+(?:of\s+)?(?!may\b){_MONTHS}\b",
    re.IGNORECASE,
)
_MINUTE_WORDS = (
    (re.compile(r"\bforty[- ]five\b", re.IGNORECASE), "45"),
    (re.compile(r"\bthirty\b", re.IGNORECASE), "30"),
    (re.compile(r"\bfifteen\b", re.IGNORECASE), "15"),
)
_HALF_PAST = re.compile(r"\bhalf past (\d{1,2})\b", re.IGNORECASE)
_QUARTER_PAST = re.compile(r"\bquarter past (\d{1,2})\b", re.IGNORECASE)
_QUARTER_TO = re.compile(r"\bquarter to (\d{1,2})\b", re.IGNORECASE)
_NOON = re.compile(r"\b(?:noon|midday)\b", re.IGNORECASE)
_AM_PM = re.compile(r"\b([ap])\.? ?m\b\.?", re.IGNORECASE)
_CLOCK = re.compile(r"\b(\d{1,2})(?:[:.](\d{2})|\s+(15|30|45))?\s*(am|pm)?(?![\d:])", re.IGNORECASE)


def _clock_times(text: str) -> set[tuple[int, int]]:
    """Every (hour, minute) of the 24-hour day that `text` could mean."""
    text = _NOT_A_CLOCK.sub(" ", _MONTH_DAY.sub(" ", text))
    text = _HOUR_WORD.sub(lambda match: _HOUR_WORDS[(match[1] or "one").lower()], text)
    for pattern, digits in _MINUTE_WORDS:
        text = pattern.sub(digits, text)
    text = _HALF_PAST.sub(r"\1:30", text)
    text = _QUARTER_PAST.sub(r"\1:15", text)
    text = _QUARTER_TO.sub(lambda match: f"{(int(match[1]) - 1) or 12}:45", text)
    text = _NOON.sub("12:00 pm", text)
    text = _AM_PM.sub(lambda match: f"{match[1].lower()}m", text)
    found: set[tuple[int, int]] = set()
    for match in _CLOCK.finditer(text):
        hour, minute = int(match[1]), int(match[2] or match[3] or 0)
        if hour > 23 or minute > 59:
            continue
        if match[4]:
            if hour > 12:
                continue
            found.add((hour % 12 + (12 if match[4].lower() == "pm" else 0), minute))
        elif hour > 12:
            found.add((hour, minute))
        else:
            found.update({(hour % 12, minute), (hour % 12 + 12, minute)})
    return found


def mentions_time(texts: Iterable[str], hour: int, minute: int) -> bool:
    """Does any of `texts` name this clock time, as a caller or an agent might say it?"""
    return any((hour, minute) in _clock_times(text) for text in texts)


# --- A caller who only says hello ----------------------------------------------------
# Asked "Hello.", a model replied "Sure, what service would you like to book?" and looked up
# times for a service nobody had named. Callers often don't know what the clinic offers, so
# the reply greets them and says. It comes from code: instant, and the same on every call.
_JUST_A_GREETING = re.compile(
    r"^(?:\s*(?:hello|hi|hey|hiya|namaste|good (?:morning|afternoon|evening))"
    r"(?: there)?[\s,.!?]*)+$",
    re.IGNORECASE,
)


def is_just_a_greeting(text: str) -> bool:
    return _JUST_A_GREETING.match(text) is not None


def greeting_reply(clinic_name: str, service_names: Sequence[str]) -> str:
    welcome = f"Hello, welcome to {clinic_name}!"
    if not service_names:
        return f"{welcome} How can I help you today?"
    return f"{welcome} We offer {_spoken_list(service_names)}. How can I help you today?"


def _spoken_list(names: Sequence[str]) -> str:
    if len(names) == 1:
        return names[0]
    return f"{', '.join(names[:-1])} and {names[-1]}"


# --- A caller who only says "uh" ------------------------------------------------------
# Asked "Uh...", a model replied "Which day would you like?" for a booking nobody had asked
# for. A sound with no words in it gets "Sorry, I didn't catch that" and the question again,
# from code. "Uh-huh" and "mm-hmm" mean yes, so they are not on this list.
_FILLER = re.compile(
    r"^[\s.,!?\u2026-]*(?:(?:u+h+|u+m+|h+m+|e+r+m*|a+h+|e+h+)(?![-\w])[\s.,!?\u2026]*)*$",
    re.IGNORECASE,
)
NOT_CAUGHT = "Sorry, I didn't catch that."
MAX_FILLERS_IN_A_ROW = 3  # the line may be bad, so a person calls back


def is_just_filler(text: str) -> bool:
    return _FILLER.match(text) is not None


def not_caught_reply(
    earlier_caller_messages: Sequence[str],
    last_reply: str | None,
    service_names: Sequence[str],
) -> str:
    """Ask again. Before the caller has asked for anything, that means saying what we offer."""
    if has_asked_for_something(earlier_caller_messages) and last_reply:
        return f"{NOT_CAUGHT} {_last_question(last_reply.removeprefix(NOT_CAUGHT).strip())}"
    if not service_names:
        return f"{NOT_CAUGHT} How can I help you today?"
    return f"{NOT_CAUGHT} We offer {_spoken_list(service_names)}. Which one would you like to book?"


_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


_SHORT_QUESTION_WORDS = 5


def _last_question(reply: str) -> str:
    """ "Sure, a consultation. Which day would you like?" is asked again as just the question.

    A short one like "Which would suit you?" only makes sense with the choices before it,
    so then the whole reply is said again.
    """
    questions = [part for part in _SENTENCE_END.split(reply) if part.endswith("?")]
    if not questions or len(questions[-1].split()) < _SHORT_QUESTION_WORDS:
        return reply
    return questions[-1]


# --- "Okay" before the caller has asked for anything ---------------------------------
# After the greeting listed the services, a caller said "Okay." and a model asked "Which day
# would you like?" for a service nobody had chosen. Later in a call, "okay" and "yes" answer a
# question, so this only applies before the caller has asked for anything.
_ACKNOWLEDGEMENT = re.compile(
    r"^(?:\s*(?:ok(?:ay|ey)?|k|yes|yeah|yep|yup|ya|sure|alright|all right|right|fine|cool|"
    r"great|good|nice|go on|go ahead|uh-huh|mm-hmm|so|well|and|thanks|thank you)[\s,.!?]*)+$",
    re.IGNORECASE,
)


def is_just_acknowledgement(text: str) -> bool:
    return _ACKNOWLEDGEMENT.match(text) is not None


def has_asked_for_something(caller_messages: Iterable[str]) -> bool:
    """Has the caller said anything more than hello, okay or uh?"""
    return any(
        not is_just_a_greeting(text)
        and not is_just_filler(text)
        and not is_just_acknowledgement(text)
        for text in caller_messages
    )


def which_service_reply(service_names: Sequence[str]) -> str:
    if not service_names:
        return f"{NOT_CAUGHT} How can I help you today?"
    return (
        f"Sorry, I didn't catch which service you'd like. We offer {_spoken_list(service_names)}. "
        "Which one would you like to book?"
    )


def too_many_fillers(caller_messages: Sequence[str]) -> HandoffDecision | None:
    """The caller's latest messages, newest last: has nothing been said for a while?

    Before the caller has asked for anything, "okay" says no more than "uh" does.
    """
    recent = caller_messages[-MAX_FILLERS_IN_A_ROW:]
    nothing_asked = not has_asked_for_something(caller_messages)

    def empty(text: str) -> bool:
        return is_just_filler(text) or (nothing_asked and is_just_acknowledgement(text))

    if len(recent) == MAX_FILLERS_IN_A_ROW and all(empty(text) for text in recent):
        return HandoffDecision(HandoffReason.REPEATED_MISUNDERSTANDING, MISUNDERSTOOD_MESSAGE)
    return None


def clock_times(text: str) -> set[tuple[int, int]]:
    """Every (hour, minute) of the day that `text` could mean: "12" is both midnight and noon."""
    return _clock_times(text)


# --- A sentence cut off in the middle --------------------------------------------------
# Speech is cut into turns at a pause, so "I would like to..." can arrive on its own. Asked
# that, a model booked a blood test nobody had mentioned. A turn that ends on a word that
# can't end a sentence gets "Sorry, I didn't catch that" instead.
_DANGLING = re.compile(
    r"\b(?:to|a|an|the|for|and|or|but|with|my|i|i'd|i'm|like|on|at|of|is|some|about)\W*$",
    re.IGNORECASE,
)


def is_unfinished(text: str) -> bool:
    return _DANGLING.search(text.strip()) is not None


# --- Which weekday did the caller say? -------------------------------------------------
_WEEKDAY_NAME = re.compile(
    r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", re.IGNORECASE
)
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def named_weekday(text: str) -> int | None:
    """The one weekday `text` names (0 is Monday), or None if it names none or several."""
    named = {match[1].lower() for match in _WEEKDAY_NAME.finditer(text)}
    if len(named) != 1:
        return None
    return [day.lower() for day in WEEKDAYS].index(named.pop())


# --- Which date did the caller mean? ----------------------------------------------------
# A model looked up Monday the 11th for "next Friday", and Tuesday for "Not Monday, next
# Thursday". Date arithmetic is done here, from the caller's own words, not by the model.
_DAY_GROUP = r"(monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
_RULED_OUT_DAY = re.compile(rf"\b(?:not|isn'?t|except)\s+(?:on\s+|a\s+)?{_DAY_GROUP}\b", re.I)
_WEEK_AFTER_NEXT_DAY = re.compile(
    rf"\bnext\s+to\s+next\s+{_DAY_GROUP}\b|\b{_DAY_GROUP}\s+after\s+next\b", re.I
)
_NEXT_WEEKS_DAY = re.compile(
    rf"\bnext\s+(?:week\s+)?{_DAY_GROUP}\b|\b{_DAY_GROUP},?\s+next\s+week\b", re.I
)
_THIS_WEEKS_DAY = re.compile(rf"\b(?:this(?:\s+coming)?|coming)\s+{_DAY_GROUP}\b", re.I)
_DAY_AFTER_TOMORROW = re.compile(r"\bday\s+after\s+tomorrow\b", re.I)
_TOMORROW = re.compile(r"\btomorrow\b", re.I)
_TODAY = re.compile(r"\b(?:today|tonight)\b", re.I)
_RULED_OUT_SOON = re.compile(
    r"\bnot\s+(?:for\s+)?(?:today|tonight|tomorrow|day\s+after\s+tomorrow)\b", re.I
)
# "Friday the 8th", "8 January": the model reads those, so they are left to it.
_NAMES_A_DATE = re.compile(
    rf"\b\d{{1,2}}(?:st|nd|rd|th)\b|\b\d{{1,2}}\s+(?:of\s+)?{_MONTH_NAMES}\b"
    rf"|\b{_MONTH_NAMES}\s+\d{{1,2}}\b|\b\d{{4}}-\d{{2}}-\d{{2}}\b",
    re.I,
)  # a month only beside a number: "May I come on Friday?" pins nothing


def _index(name: str) -> int:
    return [day.lower() for day in WEEKDAYS].index(name.lower())


def wanted_weekdays(text: str) -> set[str]:
    """The weekdays named and not ruled out: "Not Monday, Thursday" is {"thursday"}."""
    ruled_out = {match[1].lower() for match in _RULED_OUT_DAY.finditer(text)}
    return {match[1].lower() for match in _WEEKDAY_NAME.finditer(text)} - ruled_out


def wanted_weekday(text: str) -> int | None:
    """The one weekday the caller asks for (0 is Monday), or None for none or several."""
    named = wanted_weekdays(text)
    return _index(named.pop()) if len(named) == 1 else None


def names_a_date(text: str) -> bool:
    return _NAMES_A_DATE.search(text) is not None


def coming(weekday: int, today: date) -> date:
    """The next `weekday` from today on, today included."""
    return today + timedelta(days=(weekday - today.weekday()) % 7)


def day_meant(text: str, today: date) -> date | None:
    """The date the caller's words pin down, or None if they leave it open.

    "Next Friday" is the Friday of next week (Monday to Sunday), the way it was meant on
    the calls this came from. A plain "Friday" is left to the model, unless it picks a
    day that isn't a Friday.
    """
    if names_a_date(text):
        return None
    weekday = wanted_weekday(text)
    if weekday is None:
        if wanted_weekdays(text):
            return None  # "Monday or Tuesday": the model asks which
        plain = _RULED_OUT_SOON.sub(" ", text)  # "Not today, tomorrow."
        rest = _DAY_AFTER_TOMORROW.sub(" ", plain)
        offsets = {2} if _DAY_AFTER_TOMORROW.search(plain) else set()
        if _TOMORROW.search(rest):
            offsets.add(1)
        if _TODAY.search(rest):
            offsets.add(0)
        return today + timedelta(days=offsets.pop()) if len(offsets) == 1 else None
    next_monday = today + timedelta(days=7 - today.weekday())
    for pattern, monday in (
        (_WEEK_AFTER_NEXT_DAY, next_monday + timedelta(days=7)),
        (_NEXT_WEEKS_DAY, next_monday),
    ):
        for match in pattern.finditer(text):
            if _index(next(group for group in match.groups() if group)) == weekday:
                return monday + timedelta(days=weekday)
    if any(_index(match[1]) == weekday for match in _THIS_WEEKS_DAY.finditer(text)):
        return coming(weekday, today)
    return None


# --- Did the caller ask for a person at all? -------------------------------------------
# Clear requests are caught before the model runs. This looser test is for the model's own
# "caller_request" handoffs: one was made when the caller had only said "12 p.m.".
_MENTIONS_A_PERSON = _any_of(
    r"person",
    r"human",
    r"some(?:one|body)",
    r"staff",
    r"manager",
    r"receptionist",
    r"operator",
    r"team",
    r"real",
    r"doctor",
    r"nurse",
    r"transfer",
    r"connect",
    r"put me",
    r"through to",
    r"pass me",
    r"speak",
    r"talk",
    r"call (?:me )?back",
)


def mentions_a_person(texts: Iterable[str]) -> bool:
    return any(_MENTIONS_A_PERSON.search(text) for text in texts)


# --- Names that aren't names ------------------------------------------------------------
# A model saved a caller as "Unknown", and the next call greeted them "Hello Unknown".
_NOT_A_NAME = frozenset(
    {
        "unknown",
        "name unknown",
        "caller",
        "the caller",
        "customer",
        "patient",
        "anonymous",
        "none",
        "n/a",
        "na",
        "not given",
        "not provided",
        "no name",
        "user",
        "guest",
    }
)


def usable_name(name: str | None, clinic_name: str = "") -> str | None:
    """`name`, or None if it is empty or a placeholder rather than a person's name.

    The clinic's own name once got saved too: "Hello Sunrise Clinic, welcome back".
    """
    if name is None:
        return None
    cleaned = name.strip()
    if not cleaned or cleaned.casefold().strip(".") in _NOT_A_NAME | {clinic_name.casefold()}:
        return None
    return cleaned


# --- Has the caller said which day? ------------------------------------------------------
# Told to ask, a model still picked a day itself: "Physiotherapy" got Friday's times. Times
# are only looked up once the caller has said a day, or that any day will do.
_SAYS_A_DAY = _any_of(
    r"monday",
    r"tuesday",
    r"wednesday",
    r"thursday",
    r"friday",
    r"saturday",
    r"sunday",
    r"today",
    r"tonight",
    r"tomorrow",
    r"weekend",
    r"week",
    r"month",
    r"january|february|march|april|may|june|july|august|september|october|november|december",
    r"\d{1,2}(?:st|nd|rd|th)",
    r"\d{4}-\d{2}-\d{2}",
    r"any ?(?:day|time)",
    r"whenever",
    r"earliest",
    r"soonest",
    r"as soon as",
    r"(?:first|next) available",
    r"don'?t know",
    r"not sure",
    r"no idea",
    r"don'?t mind",
    r"you (?:choose|pick|decide)",
    r"free",
    r"available",
)


def mentions_a_day(texts: Iterable[str]) -> bool:
    """Has the caller said a day, or asked what is free, or said any day will do?"""
    return any(_SAYS_A_DAY.search(text) for text in texts)


# --- Has the caller said what time suits them? --------------------------------------------
# Given only a day, a model read out three times of its own choosing. The caller is asked
# first, unless they named a time or part of the day, or want to hear what is free.
_SAYS_WHEN = _any_of(
    r"morning",
    r"afternoon",
    r"evening",
    r"noon",
    r"midday",
    r"lunch\w*",
    r"after work",
    r"early",
    r"late",
    r"first thing",
    r"any ?time",
    r"anything",
    r"whenever",
    r"earliest",
    r"soonest",
    r"as soon as",
    r"(?:first|next) available",
    r"(?<!i'm )(?<!i am )(?:free|available)",
    r"openings?",
    r"what times?",
    r"which times?",
    r"slots?",
    r"options?",
    r"don'?t know",
    r"not sure",
    r"no idea",
    r"don'?t mind",
    r"you (?:choose|pick|decide)",
)
_DAY_PARTS = (
    ("morning", re.compile(r"\bmorning\b", re.IGNORECASE), 0, 12),
    ("afternoon", re.compile(r"\bafternoon\b", re.IGNORECASE), 12, 17),
    ("evening", re.compile(r"\bevening\b", re.IGNORECASE), 17, 24),
)


def says_when(texts: Iterable[str]) -> bool:
    return any(_SAYS_WHEN.search(text) or clock_times(text) for text in texts)


def day_part(text: str) -> tuple[str, int, int] | None:
    """The one part of the day `text` names, with its hours: "afternoon" is 12 to 17."""
    named = [(name, start, end) for name, word, start, end in _DAY_PARTS if word.search(text)]
    return named[0] if len(named) == 1 else None


# --- Which doctor did the caller choose? ----------------------------------------------------
# When two doctors offer a service, a model just took whoever was free first. The caller is
# asked instead, and the doctor they name is kept until they choose another one.
_TITLES = frozenset({"dr", "doctor", "nurse", "mr", "mrs", "ms", "miss", "prof", "professor"})
_WORD = re.compile(r"[^\W\d_]+")
_MIN_FUZZY_LETTERS = 4  # "row" is too close to too many words to be read as "Rao"
_SOUNDS_THE_SAME = 0.8
_ANY_STAFF = _any_of(
    r"any (?:doctor|dr|nurse|staff|one|body|of (?:them|the (?:two|doctors)|those))",
    r"any(?:one|body)",
    r"either(?: (?:one|doctor|of (?:them|the two)))?",
    r"who(?:m)?ever",
    r"no preference",
    r"whichever",
)
# These only mean "any doctor" as the answer to "which doctor?"; elsewhere they are about a time.
_NO_CHOICE = _any_of(
    r"any",
    r"both",
    r"anything",
    r"(?:doesn'?t|does not|don'?t|do not) (?:matter|mind|know|care)",
    r"not sure",
    r"no idea",
    r"you (?:choose|pick|decide)",
    r"(?:first|next) available",
    r"earliest",
    r"soonest",
)
_WANTS_SOMEONE_ELSE = _any_of(r"other", r"else", r"different", r"another", r"instead", r"not")


_THE_OTHER_ONE = _any_of(r"(?:the )?other (?:one|doctor|dr|nurse|person)")


def _name_words(name: str) -> set[str]:
    words = {word.lower() for word in _WORD.findall(name)}
    return (words - _TITLES) or words


def people_named(text: str, names: Iterable[str]) -> list[str]:
    """Which of `names` does `text` name? Speech recognition may write "Mehta" as "Meta"."""
    said = {word.lower() for word in _WORD.findall(text)}

    def heard(word: str) -> bool:
        return word in said or (
            len(word) >= _MIN_FUZZY_LETTERS
            and any(
                len(other) >= _MIN_FUZZY_LETTERS
                and other[0] == word[0]
                and SequenceMatcher(None, word, other).ratio() >= _SOUNDS_THE_SAME
                for other in said
            )
        )

    # "Priya Rao" is one person even when an "Anil Rao" works there too.
    matched = {name: sum(heard(word) for word in _name_words(name)) for name in names}
    best = max(matched.values(), default=0)
    return [name for name, count in matched.items() if count == best and best > 0]


def any_staff_will_do(text: str, *, asked_which: bool = False) -> bool:
    """Did the caller say they don't mind who they see?"""
    return _ANY_STAFF.search(text) is not None or (
        asked_which and _NO_CHOICE.search(text) is not None
    )


def wants_someone_else(text: str) -> bool:
    return _WANTS_SOMEONE_ELSE.search(text) is not None


def wants_the_other_one(text: str) -> bool:
    return _THE_OTHER_ONE.search(text) is not None


# --- Questions that need no model --------------------------------------------------------
# Every model step takes about a second and 1,100 tokens of a small Groq allowance, and live
# calls stalled for 10 to 35 seconds when it ran out. When a tool says what to ask, and there
# is nothing else to tell the caller, the question is asked from code.
_NOTHING_TO_TELL = {"wrong_weekday"}
ASK_THE_NAME = "What name shall I book it under?"


def question_from_tool(
    results: Sequence[Mapping[str, Any]], caller_words: str, *, caller_name: str | None
) -> str | None:
    """The question this turn's tool results lead to, or None if the model should reply."""
    if not results or "?" in caller_words:
        return None  # they asked something, so a set question would ignore it
    if asks_to_move(caller_words) or asks_to_cancel([caller_words]):
        return None  # "cancel that and book a blood test": there is more to deal with
    *earlier, latest = results
    for result in earlier:
        # "Thursday is full" must be said before asking what time suits the week after.
        if not result.get("requested_time_free") and _error_code(result) not in _NOTHING_TO_TELL:
            return None
    if latest.get("ask_which_staff"):
        names = _spoken_list(latest["ask_which_staff"])
        return f"We have {names} for {latest['service']}. Which one would you like to see?"
    if _error_code(latest) == "ask_the_day":
        return "Which day would suit you?"
    if latest.get("ask_time"):
        return f"What time on {spoken_day(date.fromisoformat(latest['date']))} would suit you?"
    if _error_code(latest) == "ask_the_name":
        return ASK_THE_NAME
    if "booked_for" in latest and not latest.get("already_booked"):
        name = f" for {latest['booked_for']}" if latest["booked_for"] else ""
        what = f"{latest['service']} with {latest['staff']} on {latest['when']}"
        return f"Done. {what} is booked{name}. Is there anything else I can help with?"
    if latest.get("held"):
        question = f"Shall I book it for {caller_name}?" if caller_name else ASK_THE_NAME
        return f"That's {latest['service']} with {latest['staff']} on {latest['when']}. {question}"
    return None


def _error_code(result: Mapping[str, Any]) -> str | None:
    return (result.get("error") or {}).get("code")


# --- Did the caller ask to cancel? ---------------------------------------------------------
# "Consultation" was heard as "Concelling.", and a model began cancelling a booking.
_ASKS_TO_CANCEL = _any_of(
    r"cancel\w*",
    r"call(?:ing)? (?:\w+ )?off",
    r"(?:delete|remove|drop)",
    r"(?:don'?t|do not|no longer) (?:want|need)",
    r"(?:can'?t|cannot|won'?t|not able to|unable to) (?:be able to )?(?:make|come|attend|keep)",
    r"not (?:coming|going)",
)


def asks_to_cancel(texts: Iterable[str]) -> bool:
    return any(_ASKS_TO_CANCEL.search(text) for text in texts)


# --- What an answer sounds like, given the question -----------------------------------------
# Speech recognition wrote "4:30" as "for a 30" and "Doctor Mehta" as "That's a matter". On
# their own those mean nothing, but as the answer to "which time?" or "which doctor?" they do.
# Only whole answers are read this way, and the caller still confirms before anything is booked.
_ASKS_WHAT_TIME = re.compile(r"\b(?:what|which)\b[^.?!]*\btimes?\b[^.!?]*\?", re.IGNORECASE)
_SOUNDS_LIKE_AN_HOUR = {
    "for": "4",
    "fore": "4",
    "to": "2",
    "too": "2",
    "ate": "8",
    "tree": "3",
    "won": "1",
}
_SOUNDS_LIKE_A_TIME = re.compile(
    r"^\W*(?:at\s+)?(" + "|".join(_SOUNDS_LIKE_AN_HOUR) + r"|\d{1,2})"
    r"(?:\s+(?:a\s+)?(30|15|45|thirty|fifteen|forty[- ]five))?"
    r"(?:\s*(o'?clock|[ap]\.?\s?m))?\W*$",
    re.IGNORECASE,
)
_MINUTES = {"thirty": "30", "fifteen": "15"}
_LONGEST_NAME_ANSWER = 5  # words
_ASKS_WHICH_DAY = re.compile(r"\b(?:what|which) day\b[^.!?]*\?", re.IGNORECASE)
_SOUNDS_LIKE_A_DAY = 0.8
_CLEARLY_CLOSER = 0.05


def meant(text: str, last_reply: str, staff_names: Sequence[str]) -> str:
    """`text` as the answer to `last_reply`, or unchanged if it already makes sense."""
    if _ASKS_WHAT_TIME.search(last_reply) and (match := _SOUNDS_LIKE_A_TIME.match(text)):
        hour = _SOUNDS_LIKE_AN_HOUR.get(match[1].lower(), match[1])
        minutes = (match[2] or "").lower()
        minutes = _MINUTES.get(minutes, "45" if minutes.startswith("forty") else minutes)
        suffix = f" {match[3]}" if match[3] else ""
        return f"{hour}{':' + minutes if minutes else ''}{suffix}"
    if _ASKS_WHICH_DAY.search(last_reply) and not mentions_a_day([text]):
        return _weekday_like(text) or text
    offered = people_named(last_reply, staff_names)
    if (
        "?" in last_reply
        and len(offered) > 1
        and len(text.split()) <= _LONGEST_NAME_ANSWER
        and not people_named(text, offered)
        and not any_staff_will_do(text, asked_which=True)
        and not mentions_a_day([text])
    ):
        alike = [name for name in offered if _sounds_like_name(text, name)]
        if len(alike) == 1:
            return alike[0]
    return text


def _weekday_like(text: str) -> str | None:
    """ "Tursday" is Thursday. Only a one-word answer, and only if no other day is as close."""
    words = _WORD.findall(text)
    if len(words) != 1:
        return None
    close = sorted(
        ((SequenceMatcher(None, day.lower(), words[0].lower()).ratio(), day) for day in WEEKDAYS),
        reverse=True,
    )
    (best, day), (second, _) = close[:2]
    return day if best >= _SOUNDS_LIKE_A_DAY and best - second >= _CLEARLY_CLOSER else None


def _consonants(word: str) -> str:
    """ "Mehta" is "mt" and "matter" is "mtr": the sounds that survive bad recognition."""
    kept = re.sub(r"[aeiouhwy]", "", word.lower())
    return re.sub(r"(.)\1+", r"\1", kept)


def _sounds_like_name(text: str, name: str) -> bool:
    for part in _name_words(name):
        sound = _consonants(part)
        for word in _WORD.findall(text):
            heard = _consonants(word)
            if not sound or word[0].lower() != part[0]:
                continue
            # A one-consonant name like Rao must match exactly: "Rowe", "raw".
            if heard == sound or (len(sound) > 1 and heard[:-1] == sound):
                return True
    return False


# --- What is the caller's name? ------------------------------------------------------------
# A model skipped asking for it, and saved "Unknown". The name is what staff see on the
# bookings page, so it is asked for from code, and only one the caller said is kept.
_ASKS_THE_NAME = re.compile(r"\bname\b[^.!?]*\?", re.IGNORECASE)
_GIVES_A_NAME = re.compile(
    r"\b(?:my name is|my name'?s|name is|this is|i am|i'm|it'?s for|book it (?:for|under)|"
    r"under(?: the name)?(?: of)?)\s+(.+)",
    re.IGNORECASE,
)
_BEFORE_A_NAME = re.compile(
    r"^(?:\W*(?:yes|yeah|yep|sure|ok(?:ay)?|it'?s|its|for|um+|uh+|name)\b)+\W*", re.IGNORECASE
)
_MOST_WORDS_IN_A_NAME = 3
_NEVER_IN_A_NAME = frozenset(
    {
        "a",
        "about",
        "actually",
        "afternoon",
        "ahead",
        "all",
        "am",
        "an",
        "and",
        "another",
        "any",
        "appointment",
        "are",
        "at",
        "back",
        "be",
        "book",
        "booking",
        "but",
        "bye",
        "calling",
        "can",
        "cancel",
        "change",
        "confirm",
        "consultation",
        "correct",
        "day",
        "different",
        "do",
        "doctor",
        "don",
        "earlier",
        "evening",
        "fine",
        "free",
        "friday",
        "from",
        "go",
        "going",
        "good",
        "got",
        "have",
        "having",
        "hello",
        "here",
        "hi",
        "how",
        "i",
        "in",
        "instead",
        "is",
        "it",
        "just",
        "know",
        "later",
        "like",
        "looking",
        "me",
        "mind",
        "monday",
        "morning",
        "my",
        "name",
        "never",
        "new",
        "no",
        "not",
        "nothing",
        "now",
        "nurse",
        "of",
        "ok",
        "okay",
        "on",
        "one",
        "or",
        "other",
        "please",
        "pm",
        "problem",
        "ready",
        "right",
        "same",
        "saturday",
        "sick",
        "so",
        "sorry",
        "sunday",
        "sure",
        "thank",
        "thanks",
        "that",
        "the",
        "there",
        "thursday",
        "time",
        "to",
        "today",
        "tomorrow",
        "trying",
        "tuesday",
        "unknown",
        "wait",
        "want",
        "wednesday",
        "what",
        "when",
        "which",
        "who",
        "why",
        "will",
        "with",
        "yeah",
        "yes",
        "you",
        "your",
    }
)
_SAME_NAME = 0.75


def asks_the_name(reply: str) -> bool:
    return _ASKS_THE_NAME.search(reply) is not None


def callers_name(turns: Iterable[tuple[str, str]]) -> str | None:
    """The name the caller gave, from (speaker, text) turns. The latest one wins."""
    found = None
    last_reply = ""
    for speaker, text in turns:
        if speaker == "agent":
            last_reply = text
            continue
        introduced = _GIVES_A_NAME.search(text)
        if introduced is not None:
            found = _as_name(introduced[1]) or found
        elif asks_the_name(last_reply):
            found = _as_name(_BEFORE_A_NAME.sub("", text)) or found
    return found


def _as_name(text: str) -> str | None:
    """ "tanisha please" is Tanisha; "Priya. A consultation" is Priya; "never mind" is nobody."""
    part = re.split(r"[.,!?;]|\bplease\b|\bthank", text.strip(), maxsplit=1, flags=re.IGNORECASE)[0]
    words = part.split()
    if not 1 <= len(words) <= _MOST_WORDS_IN_A_NAME:
        return None
    if any(word.lower() in _NEVER_IN_A_NAME or not re.match(r"[^\W\d_]", word) for word in words):
        return None
    return " ".join(word[0].upper() + word[1:] for word in words)


def was_said(name: str, texts: Iterable[str]) -> bool:
    """Did the caller say this name, more or less? A model has made one up."""
    said = {word.lower() for text in texts for word in _WORD.findall(text)}
    return all(
        any(SequenceMatcher(None, word, other).ratio() >= _SAME_NAME for other in said)
        for word in (part.lower() for part in _WORD.findall(name))
    )


def tidy_name(name: str | None) -> str | None:
    """Speech recognition writes names as "SEMA" or "sema"; staff should see "Sema"."""
    if name is None:
        return None
    return " ".join(
        word.capitalize() if word.isupper() or word.islower() else word for word in name.split()
    )


_OWN_NAME = re.compile(
    r"\b(?:my name is|my name'?s|this is|i am|i'm|call me)\s+(.+)", re.IGNORECASE
)


def is_own_name(name: str, turns: Iterable[tuple[str, str]]) -> bool:
    """Did the caller give this as their own name ("my name is Ravi"), not someone else's?"""
    for speaker, text in turns:
        said = _OWN_NAME.search(text) if speaker == "caller" else None
        found = _as_name(said[1]) if said is not None else None
        if found is not None and found.lower() == name.lower():
            return True
    return False
