import pytest

from agent.safety import Sentences, check_sentence, is_gas_alarm


@pytest.mark.parametrize("said", [
    "I smell gas in the kitchen", "there's a gas smell downstairs", "I think the gas line is leaking",
    "it smells like rotten eggs", "the carbon monoxide thing is beeping", "my CO alarm went off",
    "there's a leak, I think it's gas"])
def test_alarm(said):
    assert is_gas_alarm(said)


@pytest.mark.parametrize("said", ["my gas furnace is not heating", "the sink is leaking", "it smells bad in the bathroom",
                                  "I have a gas water heater and no hot water"])
def test_no_alarm(said):
    assert not is_gas_alarm(said)


def test_short_answers_to_our_question():
    asked = "Do you smell gas, or is a carbon monoxide alarm sounding?"
    assert is_gas_alarm("Yes, a little", asked) and is_gas_alarm("I think so", asked)
    assert not is_gas_alarm("No, I don't smell any gas", asked)
    assert is_gas_alarm("No, but the carbon monoxide alarm beeped", asked)
    assert not is_gas_alarm("Yes", "Is 1 PM fine for you?")


@pytest.mark.parametrize("text", [
    "The visit is $89.", "It costs 89 dollars.", "Shall I book that for you?", "Your address is 12 Oak Street, is that right?",
    "Would you like it booked for Monday?", "I can check if you are free then."])
def test_allowed(text, caller, business):
    assert check_sentence(text, caller, business) is None


@pytest.mark.parametrize("text", [
    "That will be about $250.", "Usually two hundred dollars.", "It is $89.50.", "You're all booked for Monday.",
    "Your visit is confirmed.", "I've scheduled that.", "Your visit is cancelled.", "Dana is on her way.",
    "We'll be there within the hour."])
def test_replaced(text, caller, business):
    assert check_sentence(text, caller, business)


def test_booked_is_allowed_after_a_booking(caller, business):
    caller.booked.append("234567")
    assert check_sentence("You're all booked for Monday.", caller, business) is None


def test_sentences_from_a_stream():
    s, out = Sentences(), []
    for ch in "Dr. Reed, it's **$89.50** at 8 a.m. on Oak St. today. Is that OK? Good":
        out += s.add(ch)
    out += s.flush()
    assert out == ["Dr. Reed, it's $89.50 at 8 a.m. on Oak St. today.", "Is that OK?", "Good"]


def test_list_lines_are_sentences():
    s, out = Sentences(), []
    for ch in "Open times:\n- Monday, 1 PM to 3 PM\n2. Tuesday at 8 a.m.\n\nWhich one?":
        out += s.add(ch)
    assert out + s.flush() == ["Open times:", "Monday, 1 PM to 3 PM.", "Tuesday at 8 a.m.", "Which one?"]
