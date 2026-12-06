from django import template

register = template.Library()

CONFIDENCE_LABELS = {
    None: "No ratings",
    1: "Unsure",
    3: "Unsure",  # legacy mid-tier
    5: "Confident",
}

DIFFICULTY_LABELS = {
    "easy": "Beginner",
    "medium": "Intermediate",
    "hard": "Advanced",
}


@register.filter
def get_item(mapping, key):
    """Dictionary lookup by variable key (missing keys render empty)."""
    if not mapping:
        return ""
    try:
        return mapping.get(key, "")
    except AttributeError:
        return ""


@register.filter
def difficulty_label(value):
    """Map stored difficulty code(s) to display label(s).

    Accepts a single code (``easy``) or comma-joined codes
    (``easy,medium,hard``) from multi-select AI generate jobs.
    """
    if value is None:
        return ""
    text = str(value).strip()
    if "," in text:
        labels = [
            DIFFICULTY_LABELS.get(part.strip().lower(), part.strip())
            for part in text.split(",")
            if part.strip()
        ]
        return ", ".join(labels)
    return DIFFICULTY_LABELS.get(text.lower(), str(value))


@register.filter
def confidence_label(value):
    """Map numeric confidence (1/3/5) to display label."""
    if value is None or value == "":
        return CONFIDENCE_LABELS[None]
    try:
        return CONFIDENCE_LABELS.get(int(value), str(value))
    except (TypeError, ValueError):
        return str(value)


@register.filter
def confidence_tier_key(value):
    """Map numeric confidence to tier CSS key (none/low/average/high)."""
    from apps.analytics.confidence import confidence_tier_key as tier_key_fn

    if value is None or value == "":
        return tier_key_fn(None)
    try:
        return tier_key_fn(int(value))
    except (TypeError, ValueError):
        return "none"


@register.filter
def confidence_tier_badge(value):
    """Map tier key to display label."""
    from apps.analytics.confidence import CONFIDENCE_TIER_LABELS

    if value in CONFIDENCE_TIER_LABELS:
        return CONFIDENCE_TIER_LABELS[value]
    return str(value)


@register.filter
def plain_feedback(value):
    """Strip JSON wrappers from AI feedback for display."""
    from apps.ai.normalize import normalize_feedback_text

    return normalize_feedback_text(str(value or ""))
