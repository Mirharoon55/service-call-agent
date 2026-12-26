"""The tools the model sees, and the check of what it sends."""

from __future__ import annotations

from .business import Business


def tool_list(b: Business, web: bool = False) -> list[dict]:
    service = {"type": "string", "enum": list(b.services)}
    zip = {"type": "string", "description": "5-digit ZIP code of the address"}

    def tool(name: str, text: str, needed: dict, optional: dict | None = None) -> dict:
        return {"name": name, "description": text, "input_schema": {
            "type": "object", "properties": {**needed, **(optional or {})},
            "required": list(needed), "additionalProperties": False}}

    # What a visitor of the website types about themselves is a claim, so the chat asks for more.
    phone = {"phone": {"type": "string", "description": "10-digit phone number" if web else
                       "only if it differs from the number they call from"}}
    code = {"code": {"type": "string", "description": "the 6-digit visit code"}}
    must, may = (phone, {}) if web else ({}, phone)
    return [
        tool("find_times", "Free visit times for a job. Call it before you name any time, and again when the caller "
             "wants another day.", {"service": service, "zip": zip},
             {"day": {"type": "string", "description": "first day to look at, YYYY-MM-DD; leave out for the soonest"}}),
        tool("book_visit", "Books one time that find_times returned in this call. Use it only after the caller chose "
             "the time and confirmed the address. The confirmation is read to the caller for you.",
             {"service": service, "time": {"type": "string", "description": "the 'time' value from find_times"},
              "name": {"type": "string"}, "street": {"type": "string", "description": "house number and street"},
              "zip": zip, **must},
             {**may, "note": {"type": "string", "description": "what the technician should know, one sentence"}}),
        tool("my_visits", "Looks up a visit. Needs its visit code and ZIP code.", {**code, "zip": zip}) if web else
        tool("my_visits", "Open visits of this caller. Needs the ZIP code of the visit.", {"zip": zip}),
        tool("cancel_visit", "Cancels one visit after the caller said yes to cancelling it. To move a visit, book the "
             "new one first, then cancel the old one.", {**code, "zip": zip}),
        tool("take_message", "Leaves a message for the office. Use it when you can't solve the request yourself.",
             {"name": {"type": "string"}, "what": {"type": "string", "description": "one or two sentences"},
              **must}, may),
        tool("transfer_to_person", ("Shows the phone number of a person." if web else "Connects the caller to a person.")
             + " Use it when they ask for one, or when water is "
             "running and they can't stop it.",
             {"urgent": {"type": "string", "enum": ["yes", "no"],
                         "description": "yes only when water is running and they can't stop it"}}),
        tool("gas_alarm", "Use it at once when there may be gas or carbon monoxide.", {}),
        tool("hang_up", f"Ends the {'chat' if web else 'call'}. Use it when the caller says goodbye or needs nothing else. The goodbye is "
             "said for you.", {}),
    ]


def input_error(schema: dict, data: object) -> str | None:
    """With streamed tool input the SDK doesn't check it for us, so we do."""
    if not isinstance(data, dict):
        return "The input must be an object."
    if missing := [k for k in schema["required"] if k not in data]:
        return f"Missing: {', '.join(missing)}."
    for key, value in data.items():
        rule = schema["properties"].get(key)
        if rule is None:
            return f"Unknown field: {key}."
        if not isinstance(value, str) or (key in schema["required"] and not value.strip()):
            return f"{key} must be a text."
        if "enum" in rule and value not in rule["enum"]:
            return f"{key} must be one of: {', '.join(rule['enum'])}."
    return None
