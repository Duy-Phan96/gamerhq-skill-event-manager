"""Event Manager's sole supported factory; no private Host imports."""

def create_skill():
    from .skill import EventManagerSkill
    return EventManagerSkill()
