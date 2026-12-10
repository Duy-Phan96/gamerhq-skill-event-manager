"""Portable participation policy; no actor answers in public Event configuration."""
import re

DIRECT_JOIN = "direct_join"
APPLICATION_REQUIRED = "application_required"
MAX_QUESTIONS = 5
MAX_QUESTION_LENGTH = 45
MAX_ANSWER_LENGTH = 500
QUESTION_ID = re.compile(r"[A-Za-z0-9_-]{1,32}")


def questions(value):
    if not isinstance(value, (list, tuple)) or len(value) > MAX_QUESTIONS:
        raise ValueError("Choose up to five application questions.")
    result = []
    seen = set()
    for item in value:
        if not isinstance(item, dict) or set(item) - {"id", "label", "required"}:
            raise ValueError("Invalid application question.")
        key, label, required = item.get("id"), item.get("label"), item.get("required", True)
        if (not isinstance(key, str) or not QUESTION_ID.fullmatch(key) or key in seen
                or not isinstance(label, str) or not 1 <= len(label.strip()) <= MAX_QUESTION_LENGTH
                or type(required) is not bool):
            raise ValueError("Each question needs a unique ID, a short label and a required setting.")
        seen.add(key)
        result.append({"id": key, "label": label.strip(), "required": required})
    return result


def answers_for(config, supplied):
    configured = questions(config.get("applicationQuestions", []))
    if not isinstance(supplied, dict) or set(supplied) - {q["id"] for q in configured}:
        raise ValueError("Review the current application questions.")
    result = {}
    for q in configured:
        value = supplied.get(q["id"], "")
        if not isinstance(value, str) or len(value) > MAX_ANSWER_LENGTH:
            raise ValueError("Each answer must be at most 500 characters.")
        value = value.strip()
        if q["required"] and not value:
            raise ValueError("Answer all required questions.")
        if value:
            result[q["id"]] = value
    return result


def requires_application(config):
    return config.get("participationMode", DIRECT_JOIN) == APPLICATION_REQUIRED


def terms(config):
    """Changes to the advertised commitment invalidate old pending applications."""
    return tuple(config.get(key) for key in (
        "participationMode", "applicationQuestions", "name", "description", "game",
        "visibility", "kind", "startDate", "localTime", "timezone", "durationMinutes"))


def editor_policy():
    """Additive description for the existing event editor, not another schema."""
    return {"default": DIRECT_JOIN,
            "modes": [{"value": DIRECT_JOIN, "label": "Direct Join"},
                      {"value": APPLICATION_REQUIRED, "label": "Application Required",
                       "eventKinds": ["once"], "nativeOnly": True}],
            "maxQuestions": MAX_QUESTIONS, "maxQuestionLength": MAX_QUESTION_LENGTH,
            "maxAnswerLength": MAX_ANSWER_LENGTH,
            "privateInvitationRequired": True}
