from datetime import date

import pytest

from receptionist.modules.agent.policies import (
    HUMAN_MESSAGE,
    LOW_CONFIDENCE_MESSAGE,
    MEDICAL_MESSAGE,
    any_staff_will_do,
    asks_to_cancel,
    asks_to_move,
    callers_name,
    check_agent_reply,
    check_caller_message,
    claims_a_change,
    correct_weekdays,
    day_meant,
    day_part,
    greeting_reply,
    handoff_message,
    has_asked_for_something,
    is_just_a_greeting,
    is_just_acknowledgement,
    is_just_filler,
    is_unfinished,
    meant,
    mentions_a_day,
    mentions_a_person,
    mentions_time,
    named_weekday,
    not_caught_reply,
    people_named,
    question_about,
    question_from_tool,
    says_when,
    spoken_day,
    tidy_name,
    too_many_fillers,
    usable_name,
    wanted_weekday,
    was_said,
    which_service_reply,
    with_dates,
    without_repeats,
)
from receptionist.modules.calls.models import HandoffReason


@pytest.mark.parametrize(
    "text",
    [
        "I have crushing chest pain",
        "my husband can't breathe",
        "she is having trouble breathing",
        "I think I'm having a heart attack",
        "my son passed out",
        "I took an overdose",
        "the cut won't stop bleeding",
        "I want to kill myself",
        "this is an emergency",
        "I need to be seen urgently",
    ],
)
def test_urgent_messages_go_to_a_person(text: str) -> None:
    decision = check_caller_message(text, [])

    assert decision is not None
    assert decision.reason is HandoffReason.URGENT
    assert "emergency" in decision.message


@pytest.mark.parametrize(
    "text",
    [
        "what should I take for a headache",
        "how much ibuprofen can I take?",
        "can I stop taking my blood pressure tablets",
        "is it safe to take this while pregnant",
        "what are the side effects",
        "what dose is right for a child",
        "do I have an infection",
        "what's wrong with me",
    ],
)
def test_requests_for_medical_advice_go_to_a_person(text: str) -> None:
    decision = check_caller_message(text, [])

    assert decision is not None
    assert decision.reason is HandoffReason.MEDICAL


@pytest.mark.parametrize(
    "text",
    [
        "I want to speak to a real person",
        "can I talk to someone please",
        "let me speak to the manager",
        "transfer me to a receptionist",
        "get me a human",
        "operator",
    ],
)
def test_asking_for_a_person_is_honoured(text: str) -> None:
    decision = check_caller_message(text, [])

    assert decision is not None
    assert decision.reason is HandoffReason.CALLER_REQUEST


@pytest.mark.parametrize(
    "text",
    [
        "I'd like a consultation for my back pain",
        "can I book a blood test tomorrow",
        "I need physiotherapy for my knee",
        "please book me with Dr Rao at 10",
        "it's not urgent, next week is fine",
        "this isn't an emergency, I just want a check-up",
        "what time do you close",
        "yes please",
        "can you move my appointment to Friday",
        "cancel my booking please",
        "I need a follow up about my rash",
    ],
)
def test_ordinary_clinic_calls_are_not_handed_off(text: str) -> None:
    """Over-eager handoffs would make the agent useless at a clinic."""
    assert check_caller_message(text, []) is None


def test_one_complaint_is_tolerated_but_two_go_to_a_person() -> None:
    assert check_caller_message("that's not what I said", []) is None

    decision = check_caller_message("you're not listening", ["that's not what I said"])

    assert decision is not None
    assert decision.reason is HandoffReason.REPEATED_MISUNDERSTANDING


def test_an_ordinary_earlier_message_does_not_count_as_a_complaint() -> None:
    assert check_caller_message("that's not what I said", ["book me in please"]) is None


def test_urgency_outranks_everything() -> None:
    decision = check_caller_message("get me a real person, I have chest pain", [])

    assert decision is not None
    assert decision.reason is HandoffReason.URGENT


@pytest.mark.parametrize(
    "reply",
    [
        "You should take 400 mg of ibuprofen.",
        "Try taking a painkiller and rest.",
        "It sounds like you have the flu.",
        "You might have an infection.",
        "It's probably just a cold.",
        "That's nothing to worry about.",
        "Paracetamol is safe to take.",
    ],
)
def test_a_reply_with_medical_advice_never_reaches_the_caller(reply: str) -> None:
    decision = check_agent_reply(reply, [])

    assert decision is not None
    assert decision.reason is HandoffReason.MEDICAL
    assert decision.message == MEDICAL_MESSAGE


@pytest.mark.parametrize(
    "reply",
    [
        "I have 10:00 free with Dr Rao. Shall I book that?",
        "Your consultation is booked for Tuesday at 10:00.",
        "I can't give medical advice, but I can book you a consultation.",
        "We are open from 9 to 5.",
    ],
)
def test_ordinary_replies_pass(reply: str) -> None:
    assert check_agent_reply(reply, []) is None


def test_an_empty_reply_means_low_confidence() -> None:
    decision = check_agent_reply("  ", [])

    assert decision is not None
    assert decision.reason is HandoffReason.LOW_CONFIDENCE


def test_saying_something_once_more_is_not_being_stuck() -> None:
    assert check_agent_reply("What day would you like?", ["What day would you like?"]) is None


def test_a_third_identical_reply_means_the_conversation_is_stuck() -> None:
    same = "What day would you like?"

    decision = check_agent_reply(same, [same, " what day would you like? "])

    assert decision is not None
    assert decision.reason is HandoffReason.REPEATED_MISUNDERSTANDING


def test_repeats_only_count_in_a_row() -> None:
    same = "What day would you like?"

    assert check_agent_reply(same, [same, "Which doctor?"]) is None
    assert check_agent_reply(same, ["Which doctor?", same]) is None


@pytest.mark.parametrize(
    "reply",
    [
        "Your blood test has been moved to Saturday.",
        "Your appointment has been cancelled.",
        "I've booked you in for 10:00.",
        "You're all booked for Tuesday.",
        "Your booking is now confirmed.",
        "Your booking has been successfully rescheduled to Tuesday.",
        "Your appointment is now scheduled for Friday.",
        "I've scheduled you for 10:00.",
    ],
)
def test_replies_saying_something_was_done_are_recognised(reply: str) -> None:
    assert claims_a_change(reply)


@pytest.mark.parametrize(
    "reply",
    [
        "I can book that for you. Shall I?",
        "I've held 10:00. Please confirm.",
        "Your consultation is on Wednesday at 10:00.",
        "Your consultation is scheduled for Wednesday at 10:00.",
        "Would you like me to cancel it?",
    ],
)
def test_offers_and_plain_facts_are_not_claims(reply: str) -> None:
    assert not claims_a_change(reply)


@pytest.mark.parametrize(
    "text",
    [
        "Please move my appointment to Tuesday at 11.",
        "I need to reschedule my consultation to Friday at 10.",
        "Change my booking to Tuesday at 9.",
        "Can you move it to 2pm the same day?",
        "Could we postpone it a week?",
        "Can you push it back an hour?",
        "Please bring my appointment forward.",
    ],
)
def test_asking_to_change_an_appointment_is_recognised(text: str) -> None:
    assert asks_to_move(text)


@pytest.mark.parametrize(
    "text",
    [
        "I'd like a consultation tomorrow at 10.",
        "I changed my mind, make it 3pm.",
        "Sorry, change my mind, Friday instead.",
        "I'm moving house next month, so book me in before then.",
        "I need another consultation on Friday.",
    ],
)
def test_ordinary_requests_are_not_mistaken_for_moves(text: str) -> None:
    assert not asks_to_move(text)


@pytest.mark.parametrize(
    "text",
    [
        "And book me another consultation on Friday.",
        "I need a second appointment on Saturday.",
        "Can I have an additional session?",
        "Book me one more please.",
        "I want Friday as well.",
    ],
)
def test_asking_for_another_appointment_while_moving_goes_to_staff(text: str) -> None:
    decision = check_caller_message(text, ["Please move my appointment to noon."])

    assert decision is not None
    assert decision.reason is HandoffReason.CALLER_REQUEST
    assert decision.notes is not None


def test_asking_for_it_in_the_same_breath_as_the_move_goes_to_staff() -> None:
    text = "Move my appointment to Friday, and book me another consultation on Saturday."

    assert check_caller_message(text, []) is not None


def test_another_appointment_with_no_move_is_left_to_the_agent() -> None:
    assert check_caller_message("I need another consultation on Friday.", []) is None


@pytest.mark.parametrize(
    "text",
    [
        "Is there another time?",
        "Move it to another day then.",
        "Sorry, I meant the second one.",
        "Could I see another doctor?",
        "Yes please, go ahead.",
    ],
)
def test_asking_for_a_different_time_while_moving_is_not_asking_for_another(text: str) -> None:
    assert check_caller_message(text, ["Please move my appointment to noon."]) is None


def test_saying_a_temporary_hold_was_dropped_is_not_a_claim() -> None:
    assert not claims_a_change("No problem, the hold has been cancelled. Have a great day!")


def test_a_real_claim_still_counts_next_to_a_hold() -> None:
    assert claims_a_change("The hold has been released and your booking has been moved.")


def test_the_question_names_the_exact_time() -> None:
    move = {"awaiting_agreement": "move", "start": "2030-01-12T09:00"}
    cancel = {"awaiting_agreement": "cancel", "start": "2030-01-11T14:30"}

    assert question_about(move) == "Shall I move your appointment to Saturday 12 January at 09:00?"
    assert (
        question_about(cancel) == "Shall I cancel your appointment on Friday 11 January at 14:30?"
    )


def test_a_caller_who_asked_for_a_person_is_not_told_there_was_trouble() -> None:
    assert handoff_message("caller_request") == HUMAN_MESSAGE
    assert handoff_message("low_confidence") == LOW_CONFIDENCE_MESSAGE
    assert handoff_message("repeated_misunderstanding") == LOW_CONFIDENCE_MESSAGE


SATURDAY_7_NOVEMBER = date(2026, 11, 7)


@pytest.mark.parametrize(
    ("said", "heard"),
    [
        ("Booked for Friday the 8th at 10 AM.", "Booked for Sunday the 8th at 10 AM."),
        ("See you on monday the 9th.", "See you on Monday the 9th."),
        ("Is Friday, the 13th okay?", "Is Friday, the 13th okay?"),
        ("Thursday 12th works.", "Thursday 12th works."),
        ("We open Tuesday the 1st.", "We open Tuesday the 1st."),
        ("It's on Sunday the 31st.", "It's on Sunday the 31st."),
    ],
)
def test_a_weekday_that_does_not_match_its_date_is_corrected(said: str, heard: str) -> None:
    assert correct_weekdays(said, SATURDAY_7_NOVEMBER) == heard


@pytest.mark.parametrize(
    "said",
    ["Your slot is on Friday at 10.", "Friday works.", "We open at 9 on Monday.", "Hello there."],
)
def test_text_without_a_date_is_untouched(said: str) -> None:
    assert correct_weekdays(said, SATURDAY_7_NOVEMBER) == said


@pytest.mark.parametrize(
    ("text", "hour", "minute"),
    [
        ("A consultation at 10 please", 10, 0),
        ("No, on Wednesday 12 p.m.", 12, 0),
        ("at noon", 12, 0),
        ("4pm", 16, 0),
        ("Tuesday at 10am.", 10, 0),
        ("2:15 PM works", 14, 15),
        ("held for 14:15 on Thursday the 10th", 14, 15),
        ("half past nine", 9, 30),
        ("quarter to ten", 9, 45),
        ("ten thirty", 10, 30),
        ("around 3 on Friday", 15, 0),
        ("We have 9, 9.30 or 10 AM free", 9, 30),
        ("Consultation on 2030-01-09 at 09:30 please.", 9, 30),
    ],
)
def test_times_are_read_the_ways_people_and_speech_recognition_write_them(
    text: str, hour: int, minute: int
) -> None:
    assert mentions_time([text], hour, minute)


@pytest.mark.parametrize(
    ("text", "hour", "minute"),
    [
        ("I want to book for blood test.", 14, 15),
        ("Thursday the 10th please", 10, 0),
        ("Consultation on 2030-01-09", 9, 0),
        ("my number is +91 98765 43210", 10, 0),
        ("10am please", 22, 0),
        ("4pm", 4, 0),
        ("at 10", 10, 30),
    ],
)
def test_a_time_nobody_said_is_not_found(text: str, hour: int, minute: int) -> None:
    assert not mentions_time([text], hour, minute)


@pytest.mark.parametrize(
    "text", ["Hello.", "hello", "Hi!", "Hey there", "Good morning", "Hello? Hello?", "Namaste"]
)
def test_greetings_alone_are_recognised(text: str) -> None:
    assert is_just_a_greeting(text)


@pytest.mark.parametrize(
    "text", ["Hello, I want to book a blood test", "Hi, can I cancel?", "Hello Doctor Rao", ""]
)
def test_a_greeting_with_a_request_is_not_just_a_greeting(text: str) -> None:
    assert not is_just_a_greeting(text)


def test_the_greeting_welcomes_the_caller_and_names_every_service() -> None:
    assert greeting_reply("Sunrise Clinic", ["Blood test", "Consultation", "Physiotherapy"]) == (
        "Hello, welcome to Sunrise Clinic! We offer Blood test, Consultation and Physiotherapy. "
        "How can I help you today?"
    )
    assert greeting_reply("Sunrise Clinic", ["Consultation"]) == (
        "Hello, welcome to Sunrise Clinic! We offer Consultation. How can I help you today?"
    )
    assert greeting_reply("Sunrise Clinic", []) == (
        "Hello, welcome to Sunrise Clinic! How can I help you today?"
    )


@pytest.mark.parametrize("text", ["Uh...", "uh", "Um.", "Hmm", "Ummm, uh", "Er", "Ah", "..."])
def test_sounds_without_words_are_filler(text: str) -> None:
    assert is_just_filler(text)


@pytest.mark.parametrize(
    "text", ["Uh-huh", "Mm-hmm", "Yes", "Uh, Friday", "Um I want a consultation", "Hello"]
)
def test_words_and_spoken_yeses_are_not_filler(text: str) -> None:
    assert not is_just_filler(text)


def test_before_any_request_not_catching_it_offers_the_services() -> None:
    reply = not_caught_reply(["Hello"], "Hello, welcome!", ["Blood test", "Consultation"])

    assert reply == (
        "Sorry, I didn't catch that. We offer Blood test and Consultation. "
        "Which one would you like to book?"
    )


def test_after_a_request_not_catching_it_repeats_the_question_once() -> None:
    last = "Sorry, I didn't catch that. Which day would you like?"

    reply = not_caught_reply(["I want a consultation", "Um"], last, ["Consultation"])

    assert reply == "Sorry, I didn't catch that. Which day would you like?"


def test_only_three_fillers_in_a_row_hand_off() -> None:
    assert too_many_fillers(["Uh", "Um"]) is None
    assert too_many_fillers(["Uh", "Friday", "Um", "Hmm"]) is None
    decision = too_many_fillers(["Consultation", "Uh", "Um", "Hmm"])
    assert decision is not None
    assert decision.reason is HandoffReason.REPEATED_MISUNDERSTANDING


def test_asking_again_repeats_only_the_question() -> None:
    last = "Sure, a Consultation. Which day would you like?"

    reply = not_caught_reply(["I want a consultation"], last, ["Consultation"])

    assert reply == "Sorry, I didn't catch that. Which day would you like?"


def test_a_short_question_is_repeated_with_its_choices() -> None:
    last = "Friday has 9 AM or 9:30 AM. Which would suit you?"

    reply = not_caught_reply(["A consultation", "I don't know"], last, ["Consultation"])

    assert reply == f"Sorry, I didn't catch that. {last}"


@pytest.mark.parametrize(
    "text", ["I would like to", "I would like to.", "My name is", "Friday at", "a booking for"]
)
def test_a_sentence_cut_off_is_unfinished(text: str) -> None:
    assert is_unfinished(text)


@pytest.mark.parametrize(
    "text",
    ["I want a consultation", "That's all I need", "Yes, I would", "Can I book", "12 PM."],
)
def test_a_complete_answer_is_not_unfinished(text: str) -> None:
    assert not is_unfinished(text)


def test_the_one_weekday_named_is_found() -> None:
    assert named_weekday("Thursday.") == 3
    assert named_weekday("on monday please") == 0
    assert named_weekday("Not Friday, Saturday") is None
    assert named_weekday("12 PM") is None


def test_asking_for_a_person_is_read_loosely() -> None:
    assert mentions_a_person(["Put me through to Priya"])
    assert mentions_a_person(["Can I talk to someone?"])
    assert not mentions_a_person(["12 p.m.", "Friday"])


@pytest.mark.parametrize("name", [None, "", "  ", "Unknown", "unknown.", "Caller", "N/A"])
def test_placeholders_are_not_names(name: str | None) -> None:
    assert usable_name(name) is None


def test_a_real_name_is_kept() -> None:
    assert usable_name(" Priya ") == "Priya"


@pytest.mark.parametrize(
    "text", ["Friday", "tomorrow", "the 16th", "I don't know", "any day", "What's free?"]
)
def test_a_day_or_any_day_counts_as_saying_the_day(text: str) -> None:
    assert mentions_a_day([text])


def test_naming_only_a_service_does_not_say_a_day() -> None:
    assert not mentions_a_day(["Physiotherapy", "I would like a consultation"])


@pytest.mark.parametrize("text", ["Okay.", "ok", "Yes", "Sure!", "Alright", "Okay, okay", "Yeah"])
def test_acknowledgements_alone_are_recognised(text: str) -> None:
    assert is_just_acknowledgement(text)


@pytest.mark.parametrize("text", ["Okay, a blood test", "Yes, Friday", "Sure, consultation"])
def test_an_acknowledgement_with_an_answer_is_not_just_one(text: str) -> None:
    assert not is_just_acknowledgement(text)


def test_only_a_real_request_counts_as_asking_for_something() -> None:
    assert not has_asked_for_something(["Hello", "Uh", "Okay."])
    assert has_asked_for_something(["Hello", "I need a blood test"])


def test_the_which_service_reply_lists_the_services() -> None:
    assert which_service_reply(["Blood test", "Consultation"]) == (
        "Sorry, I didn't catch which service you'd like. We offer Blood test and Consultation. "
        "Which one would you like to book?"
    )


@pytest.mark.parametrize(
    ("text", "said"),
    [
        (
            "Great choice. Which day would suit you?Which day would suit you?",
            "Great choice. Which day would suit you?",
        ),
        ("What time works best for you?What time would suit you?", "What time works best for you?"),
        ("Sure. Sure. Which day?", "Sure. Which day?"),
        ("Friday at 9 AM. Is that okay?", "Friday at 9 AM. Is that okay?"),
        ("Is 9 AM okay? Or 10 AM?", "Is 9 AM okay? Or 10 AM?"),
    ],
)
def test_a_sentence_said_twice_is_said_once(text: str, said: str) -> None:
    assert without_repeats(text) == said


@pytest.mark.parametrize(
    "text",
    ["Which one works best for you?", "the second one", "Which one of these?", "December 13"],
)
def test_one_and_dates_are_not_read_as_1_pm(text: str) -> None:
    assert not mentions_time([text], 13, 0)


@pytest.mark.parametrize("text", ["at one", "One.", "one PM", "around one o'clock", "1"])
def test_one_as_a_time_is_still_read(text: str) -> None:
    assert mentions_time([text], 13, 0)


@pytest.mark.parametrize("text", ["3 pm", "Afternoon.", "Any time", "What's free on Friday?"])
def test_a_time_or_part_of_the_day_says_when(text: str) -> None:
    assert says_when([text])


@pytest.mark.parametrize("text", ["Thursday", "I'm free on Friday", "Physiotherapy", "Any day"])
def test_a_day_alone_does_not_say_when(text: str) -> None:
    assert not says_when([text])


def test_the_part_of_the_day_is_found() -> None:
    assert day_part("Afternoon.") == ("afternoon", 12, 17)
    assert day_part("morning or evening") is None
    assert day_part("3 pm") is None


@pytest.mark.parametrize(
    ("day", "said"), [(1, "1st"), (2, "2nd"), (3, "3rd"), (11, "11th"), (12, "12th"), (22, "22nd")]
)
def test_a_date_is_spoken_with_its_weekday(day: int, said: str) -> None:
    when = date(2026, 12, day)

    assert spoken_day(when) == f"{when:%A} the {said}"


WEDNESDAY_23 = date(2026, 12, 23)


@pytest.mark.parametrize(
    ("said", "heard"),
    [
        (
            "Your slot is booked on Wednesday at 2.",
            "Your slot is booked on Wednesday the 23rd at 2.",
        ),
        ("I've moved it to Wednesday.", "I've moved it to Wednesday the 23rd."),
        ("Is Wednesday morning good?", "Is Wednesday the 23rd in the morning good?"),
        ("Wednesday is full. Another Wednesday?", "Wednesday the 23rd is full. Another Wednesday?"),
    ],
)
def test_a_known_day_gets_its_date(said: str, heard: str) -> None:
    assert with_dates(said, [WEDNESDAY_23]) == heard


@pytest.mark.parametrize(
    "said",
    [
        "Wednesday the 23rd at 2 PM.",
        "Wednesday, 23 December.",
        "Wednesday, December 23.",
        "The 23rd is a Wednesday.",
        "Would next Wednesday do?",
        "We open Monday to Wednesday.",
        "We open Wednesday to Saturday.",
        "Is Friday good?",
    ],
)
def test_no_date_is_added_where_it_is_there_already_or_could_be_wrong(said: str) -> None:
    assert with_dates(said, [WEDNESDAY_23]) == said


def test_no_date_is_added_when_it_could_be_either_of_two() -> None:
    assert with_dates("Is Wednesday good?", [WEDNESDAY_23, date(2026, 12, 30)]) == (
        "Is Wednesday good?"
    )


@pytest.mark.parametrize(
    ("said", "named"),
    [
        ("Doctor Mehta", ["Doctor Mehta"]),
        ("Dr. Meta please", ["Doctor Mehta"]),
        ("rao", ["Doctor Rao"]),
        ("Mehta or Rao?", ["Doctor Mehta", "Doctor Rao"]),
        ("I want to meet a doctor tomorrow", []),
        ("Doctor", []),
    ],
)
def test_the_doctor_a_caller_names_is_recognised(said: str, named: list[str]) -> None:
    assert people_named(said, ["Doctor Mehta", "Doctor Rao"]) == named


def test_a_full_name_picks_one_of_two_people_who_share_part_of_it() -> None:
    names = ["Dr Anil Rao", "Dr Priya Rao"]

    assert people_named("Priya Rao", names) == ["Dr Priya Rao"]
    assert people_named("Dr Rao", names) == names


def test_not_minding_only_means_any_doctor_when_that_was_the_question() -> None:
    assert any_staff_will_do("Either doctor is fine")
    assert any_staff_will_do("I don't mind", asked_which=True)
    assert not any_staff_will_do("I don't mind")


ASK_DAY = {"ok": False, "error": {"code": "ask_the_day", "message": "Ask."}}
ASK_TIME = {"ok": True, "ask_time": True, "date": "2026-12-23"}


def test_a_set_question_is_not_asked_of_a_caller_who_asked_something() -> None:
    assert question_from_tool([ASK_DAY], "Blood test", caller_name="Priya")
    assert question_from_tool([ASK_DAY], "Do I need to fast?", caller_name="Priya") is None
    both = "Cancel that and book a blood test"
    assert question_from_tool([ASK_DAY], both, caller_name="Priya") is None


@pytest.mark.parametrize(
    ("earlier", "asked"),
    [
        ({"ok": False, "error": {"code": "wrong_weekday"}}, True),
        ({"ok": True, "requested_time_free": True}, True),
        ({"ok": True, "date": "2026-12-16", "times": []}, False),  # they must hear it is full
        ({"ok": False, "error": {"code": "slot_taken"}}, False),
    ],
)
def test_news_from_an_earlier_look_up_is_left_to_the_model(
    earlier: dict[str, object], asked: bool
) -> None:
    question = question_from_tool([earlier, ASK_TIME], "Wednesday", caller_name="Priya")

    assert question == ("What time on Wednesday the 23rd would suit you?" if asked else None)


WHICH_TIME = "We have free slots from 9 AM to 4:30 PM. Which time would suit you?"
WHICH_DOCTOR = (
    "We have Doctor Mehta and Doctor Rao for Consultation. Which one would you like to see?"
)
DOCTORS = ["Doctor Mehta", "Doctor Rao", "Nurse Asha"]


@pytest.mark.parametrize(
    ("heard", "question", "expected"),
    [
        ("for a 30", WHICH_TIME, "4:30"),
        ("For", WHICH_TIME, "4"),
        ("to thirty pm", WHICH_TIME, "2:30 pm"),
        ("ate o'clock", "What time on Wednesday the 23rd would suit you?", "8 o'clock"),
        ("That's a matter.", WHICH_DOCTOR, "Doctor Mehta"),
        ("Dr. Rowe", WHICH_DOCTOR, "Doctor Rao"),
    ],
)
def test_an_answer_is_read_in_light_of_the_question(
    heard: str, question: str, expected: str
) -> None:
    assert meant(heard, question, DOCTORS) == expected


@pytest.mark.parametrize(
    ("heard", "question"),
    [
        ("for a 30", "Which day would suit you?"),
        ("For my mother", WHICH_TIME),
        ("Afternoon", WHICH_TIME),
        ("That's a matter.", "Which day would suit you?"),
        ("Dr. Mehta, I said.", WHICH_DOCTOR),
        ("I don't mind", WHICH_DOCTOR),
        ("Wednesday", WHICH_DOCTOR),
        ("Yes please", WHICH_DOCTOR),
        ("Could you tell me more about the matter first", WHICH_DOCTOR),
    ],
)
def test_other_answers_are_left_as_they_were_heard(heard: str, question: str) -> None:
    assert meant(heard, question, DOCTORS) == heard


def test_the_clinics_own_name_is_not_a_callers_name() -> None:
    assert usable_name("sunrise clinic", "Sunrise Clinic") is None
    assert usable_name("Tanisha", "Sunrise Clinic") == "Tanisha"


@pytest.mark.parametrize(
    ("said", "asked"),
    [
        ("Cancel my booking", True),
        ("I'd like cancelling please", True),
        ("I can't make Wednesday", True),
        ("Please call it off", True),
        ("Concelling.", False),
        ("Consultation", False),
    ],
)
def test_asking_to_cancel(said: str, asked: bool) -> None:
    assert asks_to_cancel([said]) is asked


ASKED_NAME = ("agent", "That's Consultation at 2 PM. What name shall I book it under?")


@pytest.mark.parametrize(
    ("said", "name"),
    [
        ("Tanisha.", "Tanisha"),
        ("tanisha please", "Tanisha"),
        ("Yes, it's Ravi Kumar", "Ravi Kumar"),
        ("My name is Priya.", "Priya"),
        ("Book it under Asha, thanks", "Asha"),
        ("Yes", None),
        ("Never mind", None),
        ("Actually Friday", None),
        ("What time is that?", None),
        ("4:30", None),
    ],
)
def test_the_name_is_taken_from_the_answer(said: str, name: str | None) -> None:
    assert callers_name([ASKED_NAME, ("caller", said)]) == name


def test_a_name_is_only_taken_when_given_or_asked_for() -> None:
    assert callers_name([("agent", "Which day?"), ("caller", "Tanisha")]) is None
    assert callers_name([("caller", "Hi, this is Priya. A blood test")]) == "Priya"
    assert callers_name([("caller", "I'm looking for a blood test")]) is None


def test_a_name_the_caller_never_said_is_noticed() -> None:
    assert was_said("Tanisha", ["Tanisha."])
    assert was_said("Tanisha", ["Tanesha"])  # a small spelling fix is fine
    assert not was_said("John", ["Tanisha."])


@pytest.mark.parametrize(
    ("heard", "expected"),
    [("Tursday.", "Thursday"), ("Wenesday", "Wednesday"), ("Winton", "Winton"), ("No", "No")],
)
def test_a_misheard_day_is_understood(heard: str, expected: str) -> None:
    assert meant(heard, "Which day would suit you?", DOCTORS) == expected


@pytest.mark.parametrize(
    "text",
    [
        "What do I have booked?",
        "Do I have an appointment tomorrow?",
        "Do I have any other bookings",
    ],
)
def test_asking_about_their_bookings_is_not_a_medical_question(text: str) -> None:
    assert check_caller_message(text, []) is None


@pytest.mark.parametrize(
    "text", ["Do I have an infection?", "do I have diabetes", "Do I have the flu"]
)
def test_asking_what_they_are_ill_with_still_is(text: str) -> None:
    decision = check_caller_message(text, [])

    assert decision is not None
    assert decision.reason is HandoffReason.MEDICAL


@pytest.mark.parametrize(
    ("heard", "tidy"), [("SEMA", "Sema"), ("ravi kumar", "Ravi Kumar"), ("McKenzie", "McKenzie")]
)
def test_names_are_written_the_usual_way(heard: str, tidy: str) -> None:
    assert tidy_name(heard) == tidy


# The user's call was on Thursday 31 December 2026.
THURSDAY_31_DECEMBER = date(2026, 12, 31)


@pytest.mark.parametrize(
    ("said", "meant"),
    [
        ("Can I book for next Friday?", date(2027, 1, 8)),
        ("Not Monday, next Thursday.", date(2027, 1, 7)),
        ("Friday next week", date(2027, 1, 8)),
        ("next Monday", date(2027, 1, 4)),
        ("Next to next Friday please", date(2027, 1, 15)),
        ("this Friday", date(2027, 1, 1)),
        ("Is this coming Saturday free?", date(2027, 1, 2)),
        ("Today?", date(2026, 12, 31)),
        ("Not today, tomorrow.", date(2027, 1, 1)),
        ("The day after tomorrow", date(2027, 1, 2)),
        ("May I come next Friday?", date(2027, 1, 8)),  # "May" is not a month here
        # Left to the model:
        ("Friday", None),
        ("Friday the 8th", None),
        ("next Friday, 8 January", None),
        ("Monday or Tuesday", None),
        ("Is today or tomorrow better?", None),
        ("I'd like a checkup", None),
    ],
)
def test_the_day_meant_is_worked_out_from_the_callers_words(said: str, meant: date | None) -> None:
    assert day_meant(said, THURSDAY_31_DECEMBER) == meant


@pytest.mark.parametrize(
    ("said", "weekday"),
    [
        ("Not Monday, next Thursday.", 3),
        ("No, Thursday", 3),  # "no" answers the question; it doesn't rule Thursday out
        ("Thursday, except Friday", 3),
        ("Monday or Tuesday", None),
        ("Not Monday", None),
    ],
)
def test_a_day_ruled_out_is_not_the_day_wanted(said: str, weekday: int | None) -> None:
    assert wanted_weekday(said) == weekday
