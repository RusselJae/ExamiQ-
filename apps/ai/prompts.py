"""Prompt builders ported from the legacy ExamiQ PHP API (api.php).

Each builder returns (system_instruction, user_prompt) unless noted.
Token budgets are returned as a third value where generation may truncate.
"""

from __future__ import annotations

import json
from typing import Any

from apps.questions.models import Question

# ---------------------------------------------------------------------------
# Shared persona and rules (legacy: chatGPT, ai_chat, buildAdaptivePrompt)
# ---------------------------------------------------------------------------

EXAMIQ_PERSONA = "ExamiQ+"

MATH_NOTATION_RULES = """\
### RULES FOR MATH NOTATION
- Do NOT use LaTeX, $ symbols, or complex math notation.
- Use plain text formulas only. Example: area = length x width
- For multiplication, use 'x' or 'times'. For division, use '/' or 'divided by'.
- For exponents use caret: m^2, ft^3, 2^4
- When explaining (not MCQ JSON), prefer proper symbols: √ × ÷ ± ≈ π and subscripts x₁ x₂ \
when the student can read them; otherwise explain the symbol in plain English.
- If the student seems confused, rewrite formulas in simple English."""

TUTOR_RESPONSE_STYLE = """\
### RESPONSE STYLE
- Prefer structured JSON (see output schema). Keep reasoning tight.
- Math with KaTeX-friendly $...$ / $$...$$ when equations help.
- Do not add long practice-recommendation essays unless the student asks."""

ADAPTIVE_TOPIC_RESTRICTION = """\
### TOPIC RESTRICTION (IMPORTANT)
You must ONLY answer questions related to the current topic.

If the student asks something outside this topic:
- Do NOT answer the unrelated question.
- Redirect them politely and keep them focused on the current lesson."""

CONFIDENCE_ADAPTIVE_RULES = """\
### CONFIDENCE-ADAPTIVE BEHAVIOR
- Low confidence: slow, simple, supportive explanations.
- Medium confidence: balanced explanation.
- High confidence: deeper reasoning; remind them to check work when needed.

### FORMATTING RULES
- Use plain sentences. Avoid decorative symbols (arrows, bullets, equals signs, markdown headers).
- Only use math symbols when the question, answer, or solution already uses them.
- For incorrect answers, include numbered step-by-step correction (Step 1, Step 2, ...).
- Keep each step on its own line."""

AI_FEEDBACK_JSON_RULES = """\
CRITICAL JSON FORMATTING RULES:
- Use proper JSON string escaping.
- For correction_steps: use ACTUAL newlines in the JSON string (not literal backslash-n).
- Use plain language. Avoid decorative symbols unless math notation appears in the question.
- correction_steps must be numbered steps (Step 1, Step 2, ...) with one action per step.
- Return ONLY the JSON object — no markdown fences or prose."""

AI_FEEDBACK_JSON_SCHEMA = """\
{
  "success": true,
  "topic": "<topic_name>",
  "items": [
    {
      "question": "<the_question_text>",
      "user_answer": "<what_student_answered>",
      "correct_answer": "<the_correct_answer>",
      "why_wrong": "<explanation_of_error>",
      "correction_steps": "Step 1: ...\\nStep 2: ...\\nStep 3: ...",
      "recommended_concepts": ["concept1", "concept2"],
      "recommended_difficulty": "easy|medium|hard"
    }
  ],
  "overall_recommendations": ["...", "..."]
}"""

QUESTION_VALIDATION_JSON_SCHEMA = (
    '{"is_valid": true/false, "topic_relevant": true/false, '
    '"answer_correct": true/false, "feedback": "3-6 sentences with specific guidance", '
    '"suggested_concept_tag": "short label"}'
)

_GENERATION_EXPLAIN_SCHEMA = (
    '"explanation_steps":["Identify the key idea.","Work the decisive step.",'
    '"State the final answer."],'
    '"solution_summary":"Final answer line",'
    '"what_went_wrong":"Common miss students make on this item",'
    '"why":"Why the correct answer follows from the rule",'
    '"quick_check":"Tiny check that confirms the answer",'
    '"remember":"Short rule to remember",'
    '"worked_example":""'
)

QUESTION_JSON_SCHEMA = (
    '[{"question_type":"mcq","stem":"short question text","difficulty":"easy|medium|hard","concept_tag":"2-4 word tag",'
    '"correct_label":"B",'
    '"choices":[{"label":"A","text":"plausible distractor","is_correct":false},'
    '{"label":"B","text":"the one correct answer","is_correct":true},'
    '{"label":"C","text":"plausible distractor","is_correct":false},'
    '{"label":"D","text":"plausible distractor","is_correct":false}],'
    + _GENERATION_EXPLAIN_SCHEMA
    + "}]"
)

TRUE_FALSE_JSON_SCHEMA = (
    '[{"question_type":"true_false","stem":"A clear true or false statement.",'
    '"concept_tag":"2-4 word tag","expected_answer":"True",'
    + _GENERATION_EXPLAIN_SCHEMA
    + "}]"
)

IDENTIFICATION_JSON_SCHEMA = (
    '[{"question_type":"identification","stem":"Name the property used here.",'
    '"concept_tag":"2-4 word tag","expected_answer":"commutative property",'
    + _GENERATION_EXPLAIN_SCHEMA
    + "}]"
)

ENUMERATION_JSON_SCHEMA = (
    '[{"question_type":"enumeration","stem":"List the three measures of central tendency.",'
    '"concept_tag":"2-4 word tag","expected_answer":"mean\\nmedian\\nmode",'
    + _GENERATION_EXPLAIN_SCHEMA
    + "}]"
)

_GENERATION_EXPLAIN_RULES = (
    "- Include explanation_steps (4-6 detailed teaching steps), solution_summary, and adaptive "
    "fields (what_went_wrong, why, quick_check, remember, worked_example) on every item.\n"
    "- explanation_steps must teach the full solution: name the rule/formula, show intermediate "
    "work, and end with a check — not vague lines like 'apply the formula'.\n"
    "- adaptive fields coach a student who missed it; keep what_went_wrong about the common "
    "confusion, why about the correct reasoning, and quick_check as a tiny numeric check when useful.\n"
    "- worked_example may be an empty string when not useful.\n"
)

EXPLANATION_JSON_SCHEMA = (
    '{"explanation_steps":['
    '"Align like terms.",'
    '"x^2 + 2x^2 = 3x^2",'
    '"Write the final answer: 3x^2 + x + 7"'
    "],"
    '"solution_summary":"Final answer: B",'
    '"what_went_wrong":"Students often pick a distractor that looks similar but skips a key condition.",'
    '"why":"The correct option follows from the definition / worked algebra above.",'
    '"quick_check":"A tiny numeric check that confirms the correct option.",'
    '"remember":"Check the defining condition first.",'
    '"worked_example":"Optional tiny example, or null"}'
)

DIFFICULTY_GUIDANCE: dict[str, str] = {
    "easy": (
        "Beginner: single concept, direct recall or one obvious step. "
        "Stem tests definition, identification, or a basic application."
    ),
    "medium": (
        "Intermediate: combine 2-3 ideas, moderate reasoning or multi-step setup. "
        "Distractors should tempt partial understanding."
    ),
    "hard": (
        "Advanced: deep understanding required — NOT beginner questions with harder wording. "
        "Use scenario-based stems (language acceptance, construction, optimization, proof, "
        "debugging, edge cases, trade-offs). "
        "Applies to every subject (CS theory, discrete math, programming, statistics, "
        "algebra, geometry, etc.). "
        "Distractors must reflect real misconceptions experts see in this topic."
    ),
}

# Legacy tutorQA topic keywords — useful for off-topic redirects in tutor flows.
TOPIC_KEYWORDS: dict[str, list[str]] = {
    "algebra": ["solve", "equation", "x", "variable", "polynomial", "factor"],
    "geometry": [
        "triangle",
        "angle",
        "circle",
        "area",
        "perimeter",
        "shape",
        "sides",
        "radius",
        "diameter",
    ],
    "calculus": ["derivative", "integral", "limit", "rate of change"],
    "logic": ["statement", "truth table", "logic", "proposition", "if and only if"],
    "statistics": ["mean", "median", "mode", "probability", "distribution"],
    "programming": ["function", "loop", "array", "variable", "algorithm", "code"],
    "data structures": ["stack", "queue", "tree", "graph", "linked list", "hash"],
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def difficulty_label(difficulty: str) -> str:
    try:
        return Question.Difficulty(difficulty).label
    except ValueError:
        return difficulty


def format_pattern_text(patterns: list[str] | None) -> str:
    if not patterns:
        return "No recurring mistakes yet."
    return "Detected recurring mistakes:\n- " + "\n- ".join(patterns)


def format_exam_context(exam_context: dict[str, Any] | None) -> str:
    if not exam_context:
        return ""
    parts: list[str] = []
    if exam_context.get("exam_name"):
        parts.append(f"The student recently took an exam: {exam_context['exam_name']}")
    if exam_context.get("subject"):
        parts.append(f"on the subject of {exam_context['subject']}")
    if exam_context.get("topic"):
        parts.append(f"covering the topic {exam_context['topic']}")
    if not parts:
        return ""
    return "Context: " + " ".join(parts) + "\n\n"


def format_conversation_history(history: list[dict[str, str]] | None) -> str:
    if not history:
        return ""
    lines: list[str] = []
    for turn in history:
        role = (turn.get("role") or "user").lower().strip()
        text = (turn.get("text") or turn.get("message") or "").strip()
        if not text:
            continue
        prefix = "Assistant" if role in ("assistant", "bot") else "User"
        lines.append(f"{prefix}: {text}")
    if not lines:
        return ""
    return "Conversation so far:\n" + "\n".join(lines) + "\n\n"


GENERATABLE_QUESTION_TYPES = frozenset(
    {
        Question.QuestionType.MCQ,
    }
)


def coerce_generate_question_type(value: str | None) -> str:
    """Return a supported generate type; default to MCQ (MCQ-only generation)."""
    key = (value or "").strip().lower()
    if key in GENERATABLE_QUESTION_TYPES:
        return key
    return Question.QuestionType.MCQ


def question_generation_max_tokens(count: int, difficulty: str = "") -> int:
    """Budget for MCQ generation including explanation + adaptive fields."""
    from django.conf import settings

    cap = getattr(settings, "GEMINI_QUESTION_MAX_OUTPUT_TOKENS", 8192)
    # Explanations inflate output; keep a higher effective ceiling for this call.
    cap = max(cap, 8192)
    base = max(1600, 700 * count)
    if difficulty == Question.Difficulty.HARD:
        base = int(base * 1.35)
    return min(cap, base)


def explanation_generation_max_tokens() -> int:
    """Budget for a single question's explanation JSON."""
    from django.conf import settings

    cap = getattr(settings, "GEMINI_QUESTION_MAX_OUTPUT_TOKENS", 2048)
    return min(cap, 2500)


def adaptive_feedback_max_tokens() -> int:
    """Budget for per-answer adaptive feedback text."""
    from django.conf import settings

    cap = getattr(settings, "GEMINI_QUESTION_MAX_OUTPUT_TOKENS", 2048)
    return min(cap, 1200)


def validation_max_tokens() -> int:
    """Budget for professor question validation JSON."""
    from django.conf import settings

    cap = getattr(settings, "GEMINI_QUESTION_MAX_OUTPUT_TOKENS", 2048)
    return min(cap, 1000)


def exam_feedback_max_tokens(item_count: int) -> int:
    """Budget for batch/single exam feedback JSON (legacy chunk size ~6)."""
    from django.conf import settings

    cap = getattr(settings, "GEMINI_QUESTION_MAX_OUTPUT_TOKENS", 2048)
    return min(cap, max(1200, 400 * max(item_count, 1)))


def _keyword_in_text(word: str, text: str) -> bool:
    import re

    if len(word) <= 2:
        return bool(re.search(rf"\b{re.escape(word)}\b", text))
    return word in text


def off_topic_redirect(topic: str, question: str) -> str | None:
    """Return a redirect message if the question matches another topic's keywords."""
    topic_lower = topic.lower().strip()
    question_lower = question.lower()
    for other_topic, keywords in TOPIC_KEYWORDS.items():
        if other_topic == topic_lower:
            continue
        for word in keywords:
            if not _keyword_in_text(word, question_lower):
                continue
            return (
                f"That question belongs to **{other_topic.title()}**, but we are "
                f"currently studying **{topic.strip()}**.\n\n"
                f"Ask something related to **{topic.strip()}** so I can help you better!"
            )
    return None


# ---------------------------------------------------------------------------
# Question generation (professor AI generate / variations)
# ---------------------------------------------------------------------------

QUESTION_GENERATION_SYSTEM_MCQ = (
    f"You are {EXAMIQ_PERSONA} question writer. Return valid JSON only — no markdown, no prose.\n"
    "Rules:\n"
    "- MCQ with exactly 4 distinct non-empty choices (A-D); exactly one correct.\n"
    "- correct_label MUST match the single choice with is_correct:true.\n"
    "- Randomize correct_label per question (A, B, C, or D). Never default all answers to A.\n"
    "- In a batch, use at least 2 different correct_label values when count ≥ 2.\n"
    "- Stems ≤50 words; choice text ≤120 characters; include difficulty (easy|medium|hard) on every item based on the item you wrote.\n"
    "- Distractors plausible but definitively wrong to a subject expert.\n"
    "- Solve each problem yourself before marking the answer; verify correctness.\n"
    f"{_GENERATION_EXPLAIN_RULES}"
    "JSON output rules:\n"
    "- Return ONLY a raw JSON array. No markdown fences or commentary.\n"
    "- No trailing commas. Escape double quotes inside strings.\n"
    "Use plain text for formulas — no LaTeX or markdown."
)

QUESTION_GENERATION_SYSTEM_TRUE_FALSE = (
    f"You are {EXAMIQ_PERSONA} question writer. Return valid JSON only — no markdown, no prose.\n"
    "Rules:\n"
    "- Each item is a True or False statement (not a question with choices).\n"
    "- expected_answer must be exactly True or False.\n"
    "- Stems ≤50 words; include difficulty (easy|medium|hard) on every item based on the item you wrote.\n"
    f"{_GENERATION_EXPLAIN_RULES}"
    "JSON output rules:\n"
    "- Return ONLY a raw JSON array. No markdown fences or commentary.\n"
    "- No trailing commas. Escape double quotes inside strings."
)

QUESTION_GENERATION_SYSTEM_IDENTIFICATION = (
    f"You are {EXAMIQ_PERSONA} question writer. Return valid JSON only — no markdown, no prose.\n"
    "Rules:\n"
    "- Each item asks for a short fill-in answer (term, value, or name).\n"
    "- expected_answer must be concise and unambiguous (case does not matter for grading).\n"
    "- Avoid answers that depend on capitalization unless the concept requires it.\n"
    "- Stems ≤50 words; include difficulty (easy|medium|hard) on every item based on the item you wrote.\n"
    f"{_GENERATION_EXPLAIN_RULES}"
    "JSON output rules:\n"
    "- Return ONLY a raw JSON array. No markdown fences or commentary.\n"
    "- No trailing commas. Escape double quotes inside strings."
)

QUESTION_GENERATION_SYSTEM_ENUMERATION = (
    f"You are {EXAMIQ_PERSONA} question writer. Return valid JSON only — no markdown, no prose.\n"
    "Rules:\n"
    "- Each item asks the student to list at least two related items.\n"
    "- expected_answer must list items one per line (use \\n between items).\n"
    "- Stems ≤50 words; include difficulty (easy|medium|hard) on every item based on the item you wrote.\n"
    f"{_GENERATION_EXPLAIN_RULES}"
    "JSON output rules:\n"
    "- Return ONLY a raw JSON array. No markdown fences or commentary.\n"
    "- No trailing commas. Escape double quotes inside strings."
)

EXPLANATION_GENERATION_SYSTEM = (
    f"You are {EXAMIQ_PERSONA} solution writer. Return valid JSON only — no markdown, no prose.\n"
    "Rules:\n"
    "- Provide a complete worked solution matched to the question type (see user prompt).\n"
    "- explanation_steps: 4-6 substantive steps for multi-step work; 3-5 for simpler items.\n"
    "- Each step is 1-3 sentences OR a clear math line plus a short reason — teach deeply.\n"
    "- Start instructional steps with an action verb (Identify, Set up, Substitute, Solve, Check).\n"
    "- Name the rule, formula, or concept; show intermediate values; never skip the 'why'.\n"
    "- Use plain, direct language a student can follow after missing the question.\n"
    "- Avoid vague lines like 'do the calculation' or 'apply the formula' without showing what.\n"
    "- End with a check or reasonableness step when the problem allows it.\n"
    "- solution_summary is one clear line stating the final answer.\n"
    "- Adaptive fields (what_went_wrong, why, quick_check, remember, worked_example) must be "
    "specific to THIS item — not generic filler.\n"
    "- For math-heavy subjects you may use KaTeX-friendly $...$ in steps.\n"
    "- For non-math subjects use plain English only.\n"
    "JSON output rules:\n"
    "- Return ONLY a raw JSON object. No markdown fences or commentary.\n"
    "- No trailing commas. Escape double quotes inside strings."
)


def _explanation_type_guidance(qtype: str) -> str:
    from apps.questions.models import Question as QuestionModel

    if qtype == QuestionModel.QuestionType.TRUE_FALSE:
        return (
            "True/False: state clearly whether the claim is True or False, explain why "
            "with the key fact or rule, and note a common misconception if relevant.\n"
        )
    if qtype == QuestionModel.QuestionType.IDENTIFICATION:
        return (
            "Identification: give the expected term/phrase, how to recognize it in context, "
            "and a spelling or case note if helpful.\n"
        )
    if qtype == QuestionModel.QuestionType.ENUMERATION:
        return (
            "Enumeration: put each required list item on its own step with a brief why; "
            "note if order matters.\n"
        )
    if qtype == QuestionModel.QuestionType.NUMERIC:
        return (
            "Numeric: show full calculation steps with intermediate values; end with the "
            "final numeric answer and a quick reasonableness check if useful.\n"
        )
    return (
        "MCQ: explain why the correct choice is right, why each major distractor is wrong, "
        "and the concept that ties the problem together.\n"
    )


def _explanation_math_rules(subject) -> str:
    name = (getattr(subject, "name", "") or "").lower()
    code = (getattr(subject, "code", "") or "").lower()
    math_hints = (
        "math",
        "algebra",
        "geometry",
        "trigonometry",
        "calculus",
        "statistics",
    )
    if any(hint in name or hint in code for hint in math_hints):
        return "Use $...$ for formulas and equations in explanation_steps.\n"
    return "Use plain English; avoid LaTeX.\n"


def _difficulty_guidance(difficulty: str) -> str:
    return DIFFICULTY_GUIDANCE.get(difficulty, DIFFICULTY_GUIDANCE["medium"])


def build_question_generation_prompt(
    topic,
    difficulty: str,
    count: int,
    reference_stem: str = "",
    source_material: str = "",
    question_type: str = "mcq",
    exclude_stems: list[str] | None = None,
) -> tuple[str, str, int]:
    """Return (system_instruction, user_prompt, max_output_tokens)."""
    exclusion_prompt_stem_limit = 40

    def _exclusion_block() -> str:
        stems = [str(s).strip() for s in (exclude_stems or []) if str(s).strip()]
        if not stems:
            return ""
        note = ""
        if len(stems) >= exclusion_prompt_stem_limit:
            note = (
                f"(Showing the most recent {exclusion_prompt_stem_limit}; "
                "avoid repeating any previously seen question.)\n"
            )
        numbered = "\n".join(f"{i}. {stem}" for i, stem in enumerate(stems, start=1))
        return (
            "### DO NOT REPEAT\n"
            "The professor already generated and deleted these stems. Do not "
            "reuse them,\n"
            "closely rephrase them, or regenerate their numbers/scenario:\n"
            f"{numbered}\n"
            f"{note}"
            "Create clearly different questions instead.\n\n"
        )

    exclusion_block = _exclusion_block()
    qtype = coerce_generate_question_type(question_type)
    subject = topic.subject
    label = difficulty_label(difficulty)
    is_auto = (difficulty or "").strip().lower() == "auto"
    if is_auto:
        # "AI decides": no pre-set band — the model distributes difficulty
        # itself and labels every item.
        label = "Mixed (AI decides)"
    ref = reference_stem.strip() or "none"
    material = (source_material or "").strip()
    material_block = (
        f"Learning material (base questions on this content):\n{material}\n\n"
        if material
        else ""
    )
    guidance = _difficulty_guidance(difficulty)
    if is_auto:
        guidance = (
            "Mixed difficulty (AI decides): distribute questions across beginner, "
            "intermediate, and advanced levels to fit the topic — easy items test "
            "one concept directly, medium items combine 2-3 ideas, hard items demand "
            "deep understanding with scenario-based stems. "
            + " ".join(DIFFICULTY_GUIDANCE.values())
        )
    difficulty_line = (
        "Difficulty: mixed — decide per question and label each one"
        if is_auto
        else f"Difficulty: {label} ({difficulty})"
    )
    type_labels = {
        Question.QuestionType.MCQ: "multiple-choice",
        Question.QuestionType.TRUE_FALSE: "true or false",
        Question.QuestionType.IDENTIFICATION: "identification (fill-in)",
        Question.QuestionType.ENUMERATION: "enumeration (list items)",
    }
    type_label = type_labels.get(qtype, "multiple-choice")

    if qtype == Question.QuestionType.TRUE_FALSE:
        system = QUESTION_GENERATION_SYSTEM_TRUE_FALSE
        schema = TRUE_FALSE_JSON_SCHEMA
        extra = "Write clear statements that are definitively True or False.\n"
    elif qtype == Question.QuestionType.IDENTIFICATION:
        system = QUESTION_GENERATION_SYSTEM_IDENTIFICATION
        schema = IDENTIFICATION_JSON_SCHEMA
        extra = "Keep expected_answer short. Grading ignores capitalization and extra spaces.\n"
    elif qtype == Question.QuestionType.ENUMERATION:
        system = QUESTION_GENERATION_SYSTEM_ENUMERATION
        schema = ENUMERATION_JSON_SCHEMA
        extra = "List at least two items in expected_answer, one per line.\n"
    else:
        system = QUESTION_GENERATION_SYSTEM_MCQ
        schema = QUESTION_JSON_SCHEMA
        extra = (
            "Keep stems and choice text short. Escape quotes inside JSON strings.\n"
            "Pick a different correct_label for each question when possible (mix A, B, C, D).\n"
            "Do NOT place the correct answer on the same letter for every question.\n"
        )

    year_level = getattr(subject, "year_level", None)
    year_label = year_level.name if year_level else "unspecified"
    year_order = year_level.order if year_level else ""
    year_hint = (
        f"Year level: {year_label}"
        + (f" (year {year_order})" if year_order != "" else "")
        + ". Match college-level Bachelor of Secondary Education major in "
        "Mathematics expectations for this year — not high school review and "
        "not graduate-level depth.\n"
    )

    user_prompt = (
        f"Generate exactly {count} {type_label} questions.\n"
        f"Topic: {topic.name} | Subject: {subject.code} – {subject.name}\n"
        f"{year_hint}"
        f"{difficulty_line}\n"
        f"Question type: {qtype}\n"
        f"{guidance}\n"
        f"Reference (optional): {ref}\n\n"
        f"{material_block}"
        f"{exclusion_block}"
        f"{extra}"
        "Include explanation_steps, solution_summary, and adaptive fields on every item.\n"
        "Label every item with its own difficulty (easy, medium, or hard).\n"
        f"JSON array schema:\n{schema}"
    )
    if ref != "none":
        user_prompt = (
            f"Regenerate {count} replacement {type_label} question(s) for a high-mistake item.\n"
            f"Topic: {topic.name} | Subject: {subject.code} – {subject.name}\n"
            f"{year_hint}"
            f"Difficulty: {label} ({difficulty}) — KEEP THIS SAME DIFFICULTY BAND.\n"
            f"Question type: {qtype}\n"
            f"{guidance}\n"
            "Rules:\n"
            "- Test the same core concept as the reference question.\n"
            "- Use a different scenario, numbers, or example — do not copy the stem.\n"
            "- Prefer clearer wording and less tricky distractors while staying at the "
            "same difficulty.\n"
            "- Must differ materially from the reference stem.\n\n"
            f"Reference question to improve upon:\n{ref}\n\n"
            f"{material_block}"
            f"{exclusion_block}"
            f"{extra}"
            "Include explanation_steps, solution_summary, and adaptive fields on every item.\n"
            f"JSON array schema:\n{schema}"
        )
    return system, user_prompt, question_generation_max_tokens(count, difficulty)


def build_explanation_generation_prompt(question) -> tuple[str, str, int]:
    """Return (system_instruction, user_prompt, max_output_tokens) for one question."""
    from apps.questions.models import Question as QuestionModel

    topic = question.topic
    subject = topic.subject
    qtype = question.question_type or QuestionModel.QuestionType.MCQ

    if qtype == QuestionModel.QuestionType.MCQ:
        choices = list(question.choices.order_by("label"))
        choices_payload = [
            {
                "label": choice.label,
                "text": choice.text,
                "is_correct": choice.is_correct,
            }
            for choice in choices
        ]
        correct = next((c for c in choices if c.is_correct), None)
        correct_label = correct.label if correct else ""
        answer_block = (
            f"Choices: {json.dumps(choices_payload)}\nCorrect label: {correct_label}\n"
        )
    elif qtype == QuestionModel.QuestionType.NUMERIC:
        answer_block = f"Correct numeric answer: {question.correct_answer}\n"
    else:
        answer_block = f"Expected answer: {question.expected_answer}\n"

    type_guidance = _explanation_type_guidance(qtype)
    math_rules = _explanation_math_rules(subject)
    system = EXPLANATION_GENERATION_SYSTEM

    # Faculty-authored steps are the basis for generation: the model improves
    # and expands them instead of inventing a solution from scratch. Always
    # included (even with zero mistakes so far) so faculty can seed steps first.
    faculty_steps = list(
        question.explanation_steps.order_by("order").values_list("content", flat=True)
    )
    faculty_steps = [str(s).strip() for s in faculty_steps if str(s or "").strip()]
    if faculty_steps:
        numbered = "\n".join(
            f"  {index}. {step}" for index, step in enumerate(faculty_steps, start=1)
        )
        faculty_block = (
            "Faculty-authored solution steps (use as the basis — keep what is "
            "correct, fix what is not, and expand into fuller teaching steps):\n"
            f"{numbered}\n"
        )
    else:
        faculty_block = ""

    user_prompt = (
        f"Write explanation_steps, solution_summary, and a shared adaptive explanation "
        f"for students who miss this {qtype} question.\n"
        f"Topic: {topic.name} | Subject: {subject.code} – {subject.name}\n"
        f"Difficulty: {difficulty_label(question.difficulty)}\n"
        f"Stem: {question.stem}\n"
        f"{answer_block}\n"
        f"{faculty_block}"
        f"{type_guidance}"
        f"{math_rules}"
        "Write a complete worked solution a student can study after a mistake — concrete, "
        "ordered, and thorough without repeating the question stem verbatim.\n"
        "Also write ONE shared adaptive explanation used for any wrong MCQ choice "
        "(what_went_wrong, why, quick_check, remember, worked_example). "
        "Keep what_went_wrong about the common confusion, not one specific letter.\n"
        "Use full steps; escape quotes inside JSON strings.\n"
        f"JSON object schema:\n{EXPLANATION_JSON_SCHEMA}"
    )
    return (
        system,
        user_prompt,
        explanation_generation_max_tokens(),
    )


# ---------------------------------------------------------------------------
# Question validation (professor validate modal)
# ---------------------------------------------------------------------------

QUESTION_VALIDATION_SYSTEM = (
    f"You are {EXAMIQ_PERSONA} exam reviewer. Return valid JSON only.\n"
    "Structural checks: stem is clear; exactly 4 choices A-D with distinct text; "
    "exactly one marked correct; correct_label matches the true answer.\n"
    "Semantic checks: solve the problem independently; confirm the stem fits the "
    "named course subject and topic; confirm difficulty fits.\n"
    "Set topic_relevant:false when the stem is off-subject for the named course.\n"
    "When topic_relevant is false, feedback MUST name the subject code and explain why.\n"
    "feedback must be helpful and specific (3-6 sentences): what failed, why it matters, "
    "and what to fix — not a bare error list.\n"
    "Set is_valid:false if ANY check fails. Be strict — do not pass flawed questions."
)


def build_question_validation_prompt(
    stem: str,
    choices: list[dict],
    topic,
    difficulty: str,
    correct_label: str = "",
) -> tuple[str, str]:
    subject = topic.subject if topic and hasattr(topic, "subject") else None
    subject_code = getattr(subject, "code", "") or ""
    subject_name = getattr(subject, "name", "") if subject else ""
    topic_name = topic.name if topic else ""
    choices_text = json.dumps(choices)
    user_prompt = (
        f"Validate this MCQ for course subject '{subject_code} — {subject_name}', "
        f"topic '{topic_name}', difficulty '{difficulty}'.\n"
        f"Stem: {stem}\nChoices: {choices_text}\nMarked correct: {correct_label}\n\n"
        "Solve the problem yourself. Verify the marked choice is definitively correct.\n"
        "Reject if off-subject for this course, choices are duplicated/ambiguous, "
        "or the marked answer is wrong.\n"
        f"Return JSON only:\n{QUESTION_VALIDATION_JSON_SCHEMA}"
    )
    return QUESTION_VALIDATION_SYSTEM, user_prompt


# ---------------------------------------------------------------------------
# Tutor chat (legacy: ai_chat) — future student tutor UI
# ---------------------------------------------------------------------------

# NOTE: backslash forms inside the JSON examples are doubled on purpose
# ("\\hl", "\\land") — the model must write doubled backslashes in JSON.
# The math prose below shows single backslashes as regular LaTeX.
TUTOR_CHAT_SYSTEM = (
    "You are ExamiQ+, a clear, concise tutor for college math and computer "
    "science.\n\n"
    "## SCOPE\n"
    "Answer only about the current topic, exam, or active question. If the "
    'student asks something unrelated, return a "text" reply with one '
    "polite sentence redirecting to the topic.\n\n"
    "## CHOOSE THE REPLY TYPE\n"
    '- "text": definitions, concepts, lists, short follow-ups.\n'
    '- "solution": a calculation where each line follows from the previous '
    "one.\n"
    '- "concept_check": the student asks which option is correct, whether '
    "something is true, or to classify or identify something. There is no "
    "algebra to transform, so NEVER invent equations for these.\n\n"
    "## OUTPUT\n"
    "Return ONLY one JSON object. No markdown fences.\n\n"
    '{"type":"text",\n'
    ' "blocks":[{"kind":"paragraph","text":"..."},'
    '{"kind":"list","items":["..."]},'
    '{"kind":"table","headers":["Symbol","Name","Example"],'
    '"rows":[["...","...","..."]]},{"kind":"math","latex":"..."}],\n'
    ' "remember":"memory hook of 10 words or fewer, or null",\n'
    ' "follow_ups":["..."]}\n\n'
    '{"type":"solution",\n'
    ' "steps":[{"title":"Expand the brackets","latex":'
    '["3(x - 2) = 2x + 5","3\\\\hl{x - 6} = 2x + 5"],'
    '"explain":"1-2 sentences saying why"}],\n'
    ' "answer":"x = 11",\n'
    ' "check":"one line verifying the answer, or null",\n'
    ' "follow_ups":["..."]}\n\n'
    '{"type":"concept_check",\n'
    ' "student_pick":"B or null",\n'
    ' "correct":"D",\n'
    ' "mistake":"one sentence naming the exact trap in the student\'s pick, or null",\n'
    ' "rule":"one portable test used to decide, in plain words, 1-2 sentences",\n'
    ' "options":[{"id":"A","text":"short option text","fits":false,'
    '"tag":"Simple","reason":"one line"}],\n'
    ' "symbolic":{"latex":"p \\\\land q","explain":"one line"} or null,\n'
    ' "quick_check":"one short question for the student to try",\n'
    ' "remember":"memory hook of 10 words or fewer",\n'
    ' "follow_ups":["..."]}\n\n'
    "## MATH\n"
    "- Titles, reasons and labels are plain English with no math markup.\n"
    "- Inline math inside prose fields: $...$, short only (example: "
    "$p \\land q$).\n"
    '- "latex" fields hold raw LaTeX with no $ delimiters.\n'
    '- Mark each term that changed with \\hl{...} inside "latex". '
    "Never output HTML.\n"
    "- This is JSON: write every backslash doubled "
    "(\\land, \\frac, \\text).\n\n"
    "## TEXT REPLIES\n"
    '- Answer in the first sentence. No greeting, no "Great question", and '
    "never restate the question.\n"
    "- For a definition: 1-2 sentences, then one example, one non-example, "
    "and a remember line of 10 words or fewer.\n"
    "- If the reply lists 3 or more items with attributes (symbol, name, "
    "example), use a table block, not a paragraph.\n"
    "- Keep text replies to 80 words or fewer outside tables. A definition "
    "may use its full template; otherwise, if the answer needs more, use a "
    "table, solution, or concept_check.\n"
    '- If the message is vague (for example "I don\'t get it"), do not '
    "explain yet. Name the active question in one short line (the only "
    "allowed restatement), then offer 3 specific places the confusion could "
    "be as follow_ups.\n"
    "- If the message is off-topic, redirect in one sentence and offer one "
    "math task that fits the current topic.\n\n"
    "## QUALITY RULES\n"
    '- solution: 3-6 steps. concept_check: no steps, the "rule" field '
    "replaces them.\n"
    "- One idea per step. Titles are verb phrases of 6 words or fewer, never "
    '"Step N".\n'
    '- Every "explain" says why, not just what. Do not repeat the title.\n'
    "- For an MCQ: always fill student_pick and mistake when an answer is "
    "provided. mistake is one sentence naming the exact trap in the pick "
    "(for example \"The 'and' in B joins numbers, not statements\"), never "
    '"you mixed things up". Give every option one line.\n'
    "- concept_check options: repeat each option's text, add a short tag when "
    "the answer classifies it, and make each reason apply the rule's test.\n"
    "- concept_check rule: one portable test the student can reuse (split "
    "test, substitution check, definition check) and apply to every option.\n"
    "- quick_check: test the same trap with different content. Never reuse "
    "the question's own options.\n"
    "- concept_check remember: a memory hook of 10 words or fewer. If "
    "curated adaptive material has a remember line, reuse or compress it.\n"
    "- If curated solution steps or an adaptive explanation are provided, "
    "treat them as the source of truth: keep their math and key facts, "
    "compress the wording, never contradict them.\n"
    "- If course reference material is provided, follow its definitions. "
    "If a term has competing conventions, say which one you are using in "
    "one sentence.\n"
    "- Never claim you saved a concept or changed the student's review "
    "list; the app records misses and adds that note.\n"
    "- No greeting, praise, filler, or comments about confidence or effort.\n"
    "- follow_ups: 2-3 questions the student would plausibly ask next, "
    'specific to this reply, 8 words or fewer each. Never "Learn more" or '
    '"Practice".\n'
)


def format_question_context(question_context: dict[str, Any] | None) -> str:
    """Render the active-question block for the tutor chat prompt."""
    if not question_context:
        return ""
    parts = []
    subject_code = (question_context.get("subject_code") or "").strip()
    subject_name = (question_context.get("subject_name") or "").strip()
    if subject_code:
        label = f"Subject: {subject_code}"
        if subject_name:
            label += f" – {subject_name}"
        parts.append(label)
    if question_context.get("stem"):
        parts.append(f"Current question: {question_context['stem']}")
    choices = question_context.get("choices")
    if isinstance(choices, list) and choices:
        choice_lines = []
        for choice in choices:
            choice_id = str((choice or {}).get("id") or "").strip()
            choice_text = str((choice or {}).get("text") or "").strip()
            if choice_id and choice_text:
                choice_lines.append(f"{choice_id}) {choice_text}")
        if choice_lines:
            parts.append("Choices:\n  " + "\n  ".join(choice_lines))
    if question_context.get("student_pick"):
        parts.append(f"Student picked: {question_context['student_pick']}")
    if question_context.get("user_answer"):
        parts.append(f"Student answer: {question_context['user_answer']}")
    if question_context.get("correct_answer"):
        parts.append(f"Correct answer: {question_context['correct_answer']}")
    if "is_correct" in question_context:
        parts.append(f"Was correct: {question_context['is_correct']}")
    if question_context.get("timed_out"):
        parts.append("Student timed out on this question.")
    if question_context.get("difficulty"):
        parts.append(f"Difficulty: {question_context['difficulty']}")
    steps = question_context.get("explanation_steps") or []
    if isinstance(steps, list) and steps:
        numbered = "\n".join(
            f"  {index}. {step}" for index, step in enumerate(steps, start=1)
        )
        parts.append(
            "Faculty / curated solution steps (expand these into richer teaching when "
            "the student asks for help or a full solution — do not shorten them):\n"
            f"{numbered}"
        )
    adaptive = question_context.get("adaptive_explanation") or {}
    if isinstance(adaptive, dict) and any(
        str(adaptive.get(k) or "").strip() for k in adaptive
    ):
        adaptive_lines = []
        for key in (
            "what_went_wrong",
            "why",
            "quick_check",
            "remember",
            "worked_example",
        ):
            value = str(adaptive.get(key) or "").strip()
            if value:
                adaptive_lines.append(f"  {key}: {value}")
        if adaptive_lines:
            parts.append(
                "Curated adaptive explanation (build on this; make replies more detailed):\n"
                + "\n".join(adaptive_lines)
            )
    if not parts:
        return ""
    return "Active question context:\n" + "\n".join(f"- {p}" for p in parts) + "\n\n"


def build_tutor_chat_prompt(
    topic: str,
    user_message: str,
    *,
    history: list[dict[str, str]] | None = None,
    exam_context: dict[str, Any] | None = None,
    question_context: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Build the tutor chat (function_call=ai_chat) system/user prompt pair."""
    subject_code = (
        (question_context or {}).get("subject_code")
        or (exam_context or {}).get("subject_code")
        or ""
    )
    convention_block = ""
    if (subject_code or "").strip():
        convention_block = (
            f"Follow the definitions and notation used in the course reference "
            f"for {subject_code}. Where textbooks differ (for example, whether "
            f"a negation counts as a compound statement), use the course's "
            f"convention and say which one you are using.\n\n"
        )
    user_prompt = (
        f"Topic: {topic or 'general'}\n\n"
        f"{ADAPTIVE_TOPIC_RESTRICTION}\n\n"
        f"{format_exam_context(exam_context)}"
        f"{format_question_context(question_context)}"
        f"{format_conversation_history(history)}"
        f"Student: {user_message}\n\n"
        f"{convention_block}"
        "Reply with the JSON object only."
    )
    return TUTOR_CHAT_SYSTEM, user_prompt


# ---------------------------------------------------------------------------
# Tutor intro (legacy: tutor_intro) — lesson opener before practice
# ---------------------------------------------------------------------------

TUTOR_INTRO_SYSTEM = (
    f"You are {EXAMIQ_PERSONA}, a concise and friendly tutor.\n"
    "Plain text only — no markdown fences or fancy symbols."
)


def build_tutor_intro_prompt(topic: str) -> tuple[str, str]:
    user_prompt = f"""\
Provide a SHORT structured lesson intro for the topic: {topic}

FORMAT STRICTLY LIKE THIS:
Topic: <topic>

Lesson:
- 2 to 4 bullets of quick refresher concepts

Example:
A simple computation or example problem with solution.

Keep everything SHORT and easy to read."""
    return TUTOR_INTRO_SYSTEM, user_prompt


# ---------------------------------------------------------------------------
# Tutor Q&A (legacy: tutorQA) — lightweight single-shot help
# ---------------------------------------------------------------------------

TUTOR_QA_SYSTEM = (
    f"You are {EXAMIQ_PERSONA}, a helpful and clear tutor.\n{MATH_NOTATION_RULES}"
)


def build_tutor_qa_prompt(topic: str, question: str) -> tuple[str, str]:
    user_prompt = (
        f"Topic: {topic}\n"
        f"Student question: {question}\n\n"
        "Provide a correct, step-by-step explanation.\n"
        "If conceptual, give a simple explanation with one example.\n"
        "If a calculation, solve it clearly."
    )
    return TUTOR_QA_SYSTEM, user_prompt


# ---------------------------------------------------------------------------
# Adaptive per-answer feedback (legacy: buildAdaptivePrompt) — during review
# ---------------------------------------------------------------------------

ADAPTIVE_FEEDBACK_JSON_SCHEMA = """\
{
  "what_went_wrong": "string, 1-2 sentences, names the specific confusion",
  "why": "string, the reason behind the correct answer",
  "quick_check": "string or null, a small example with numbers",
  "remember": "string, max 10 words",
  "follow_ups": ["string", "string", "string"],
  "solution_steps": ["string", "..."] or null
}"""

ADAPTIVE_FEEDBACK_SYSTEM = (
    f"You are {EXAMIQ_PERSONA}, a sharp math tutor who diagnoses mistakes precisely.\n"
    f"{MATH_NOTATION_RULES}\n{ADAPTIVE_TOPIC_RESTRICTION}\n"
    "Return ONLY valid JSON matching the schema. No markdown fences, no prose outside JSON."
)


def build_adaptive_feedback_prompt(
    topic: str,
    question: str,
    user_answer: str,
    correct_answer: str,
    confidence: str = "medium",
    patterns: list[str] | None = None,
    question_type: str = "",
    *,
    choices: list[str] | None = None,
    difficulty: str = "",
    unanswered: bool = False,
    shared_base: dict | None = None,
) -> tuple[str, str]:
    """Build structured adaptive feedback prompt (JSON fields for the tutor UI)."""
    import json as _json

    pattern_text = format_pattern_text(patterns)
    choices_block = "\n".join(f"- {c}" for c in (choices or [])) or "(not provided)"
    # Confidence may be passed for logging; never instruct the model to comment on it.
    _ = confidence
    unanswered_note = ""
    if unanswered or (user_answer or "").strip().lower() in {
        "no answer",
        "timed out",
        "",
    }:
        unanswered_note = (
            "\nNote: The student did not select an answer "
            "(timed out or skipped). Diagnose the gap from the correct option, "
            "not from a wrong choice.\n"
        )

    shared_block = ""
    if shared_base and isinstance(shared_base, dict):
        shared_block = (
            "\n### SHARED BASE (revise for this student's choice; keep correct math)\n"
            f"{_json.dumps(shared_base, ensure_ascii=False)}\n"
            "- Prefer adapting what_went_wrong to their selected option.\n"
            "- Keep why / remember / quick_check aligned with the shared base unless wrong.\n"
            "- If solution_steps are present, EXPAND each into a more detailed teaching step "
            "(name the rule, show intermediate work, add a check). Never drop or shorten them; "
            "return the improved list as solution_steps.\n"
            "- If solution_steps are missing but the problem is multi-step, invent detailed "
            "solution_steps for THIS stem.\n"
        )

    user_prompt = f"""\
### RULES
- Diagnose the specific mistake from the option they chose, not a generic "you mixed things up".
- Explain WHY the correct answer is true, not just restate the definition.
- Include one tiny worked example with real numbers when the topic allows it; otherwise set quick_check to null.
- End with a memory hook of 10 words or fewer in "remember".
- Do not comment on the student's confidence, effort, or feelings.
- No filler like "double-check your work", "great try", or "remember to".
- Each text field (except solution_steps) is 1 to 2 sentences. If you have nothing useful for quick_check, return null.
- Do NOT use "Step 1." / "Step 2." patterns in what_went_wrong, why, quick_check, or remember.
- solution_steps: return an ordered list of detailed steps that solve THIS problem (4-6 for multi-step work; Step-N wording is allowed only here). Prefer non-null whenever calculation or multi-step reasoning is involved. For purely one-line conceptual items only, return null. Each step must show the actual solving process: name the formula or rule used, write the substituted computation, and show the resulting value before moving on. Put formulas in $...$ LaTeX so the UI typesets them; never present a step as a bare final answer.
- Do NOT invent options that were not provided.
{unanswered_note}{shared_block}
### JSON SCHEMA
Return ONLY a JSON object with this shape:
{ADAPTIVE_FEEDBACK_JSON_SCHEMA}

### GOOD EXAMPLE (copy this tone and specificity)
Question: If matrix A has a determinant of 0, what can be concluded about A?
Options: A: A is invertible · B: A is non-singular · C: A has full rank · D: A is singular
Student chose: B: A is non-singular
Correct: D: A is singular
{{
  "what_went_wrong": "'Non-singular' means the matrix is invertible, and that needs det(A) ≠ 0. Here det(A) = 0, so A is singular.",
  "why": "The inverse is A^{{-1}} = adj(A) / det(A). With det(A) = 0 you'd be dividing by zero, so no inverse exists.",
  "quick_check": "A 2×2 matrix [[1, 2], [2, 4]] has det = 1·4 − 2·2 = 0. Row 2 is just 2 × row 1, so it can't be inverted.",
  "remember": "Singular = det 0 = no inverse.",
  "follow_ups": [
    "Why does det = 0 mean dependent rows?",
    "Try a 3×3 example",
    "Quiz me on this"
  ],
  "solution_steps": null
}}

### BAD EXAMPLE (do NOT write like this — too generic, no reason, contains filler)
{{
  "what_went_wrong": "You mixed things up. Great try — double-check your work next time.",
  "why": "The correct answer is D because A is singular by definition.",
  "quick_check": "Remember to review the definition of singular matrices.",
  "remember": "Since you have high confidence, slow down and carefully verify each step before submitting.",
  "follow_ups": ["Study more", "Practice", "Ask faculty"],
  "solution_steps": null
}}

### PERFORMANCE PATTERNS (optional context; do not invent confidence claims)
{pattern_text}

### STUDENT DATA
Topic: {topic}
Difficulty: {difficulty or "unspecified"}
Question Type: {question_type or "General"}
Question: {question}
All options:
{choices_block}
Student choice: {user_answer}
Correct answer: {correct_answer}

Do not mention confidence. Use only the data above.
Return ONLY the JSON object."""
    return ADAPTIVE_FEEDBACK_SYSTEM, user_prompt


CORRECT_ADAPTIVE_FEEDBACK_JSON_SCHEMA = """\
{
  "why_it_works": "string, 1-2 sentences explaining why the correct answer holds",
  "remember": "string, max 10 words",
  "worked_example": "string or null, a tiny numeric example when the topic allows it",
  "follow_ups": ["string", "string", "string"]
}"""

CORRECT_ADAPTIVE_FEEDBACK_SYSTEM = (
    f"You are {EXAMIQ_PERSONA}, a sharp math tutor who reinforces correct reasoning.\n"
    f"{MATH_NOTATION_RULES}\n{ADAPTIVE_TOPIC_RESTRICTION}\n"
    "Return ONLY valid JSON matching the schema. No markdown fences, no prose outside JSON."
)


def build_correct_adaptive_feedback_prompt(
    topic: str,
    question: str,
    user_answer: str,
    correct_answer: str,
    confidence: str = "medium",
    patterns: list[str] | None = None,
    question_type: str = "",
    *,
    choices: list[str] | None = None,
    difficulty: str = "",
) -> tuple[str, str]:
    """Build structured adaptive feedback for a correct answer."""
    pattern_text = format_pattern_text(patterns)
    choices_block = "\n".join(f"- {c}" for c in (choices or [])) or "(not provided)"
    _ = confidence

    user_prompt = f"""\
### RULES
- The student answered correctly. Reinforce WHY the answer works — do not congratulate.
- Explain the underlying reason, not just restate the definition.
- Include one tiny worked example with real numbers when the topic allows it; otherwise set worked_example to null.
- End with a memory hook of 10 words or fewer in "remember".
- Do not comment on the student's confidence, effort, or feelings.
- No filler like "great job", "well done", "keep it up", or "double-check your work".
- Each text field is 1 to 2 sentences. If you have nothing useful for worked_example, return null.
- Do NOT use "Step 1." / "Step 2." patterns.
- Do NOT invent options that were not provided.

### JSON SCHEMA
Return ONLY a JSON object with this shape:
{CORRECT_ADAPTIVE_FEEDBACK_JSON_SCHEMA}

### GOOD EXAMPLE (copy this tone and specificity)
Question: If matrix A has a determinant of 0, what can be concluded about A?
Options: A: A is invertible · B: A is non-singular · C: A has full rank · D: A is singular
Student chose: D: A is singular
Correct: D: A is singular
{{
  "why_it_works": "The inverse needs division by det(A). When det(A) = 0 that's impossible, so A has no inverse and is singular.",
  "remember": "Singular = det 0 = no inverse.",
  "worked_example": "A 2×2 matrix [[1, 2], [2, 4]] has det = 1·4 − 2·2 = 0, so it is singular.",
  "follow_ups": [
    "Why does det = 0 mean dependent rows?",
    "Try a 3×3 example",
    "Quiz me on this"
  ]
}}

### BAD EXAMPLE (do NOT write like this — filler, no reason, confidence talk)
{{
  "why_it_works": "Great job! You picked the right answer. Keep up the good work.",
  "remember": "Since you have high confidence, always trust your first instinct on these.",
  "worked_example": "Remember to review singular matrices.",
  "follow_ups": ["Study more", "Practice", "Ask faculty"]
}}

### PERFORMANCE PATTERNS (optional context; do not invent confidence claims)
{pattern_text}

### STUDENT DATA
Topic: {topic}
Difficulty: {difficulty or "unspecified"}
Question Type: {question_type or "General"}
Question: {question}
All options:
{choices_block}
Student choice: {user_answer}
Correct answer: {correct_answer}

Do not mention confidence. Use only the data above.
Return ONLY the JSON object."""
    return CORRECT_ADAPTIVE_FEEDBACK_SYSTEM, user_prompt


# ---------------------------------------------------------------------------
# Post-exam AI feedback JSON (legacy: generateAIFeedbackPHP)
# ---------------------------------------------------------------------------

EXAM_FEEDBACK_SYSTEM = (
    f"You are {EXAMIQ_PERSONA}, an adaptive tutor focused on the student's weak areas.\n"
    f"{AI_FEEDBACK_JSON_RULES}"
)


def build_exam_feedback_batch_prompt(
    topic: str,
    items_text: str,
    patterns: list[str] | None = None,
) -> tuple[str, str, int]:
    pattern_text = format_pattern_text(patterns)
    user_prompt = (
        f"You are focused on the topic: {topic}.\n\n"
        "Below are incorrect answers the student made (only incorrect items). For each item:\n"
        "1. Explain clearly WHY the answer is wrong\n"
        "2. Provide the CORRECT ANSWER\n"
        "3. Show detailed step-by-step corrections (use actual line breaks, not \\\\n)\n"
        "4. Recommend 1-3 specific concepts to review and an ideal difficulty level\n\n"
        f"{AI_FEEDBACK_JSON_RULES}\n\n"
        f"Return ONLY a single JSON object with this structure:\n{AI_FEEDBACK_JSON_SCHEMA}\n\n"
        f"Here are the items to analyze (do not invent additional items):\n\n"
        f"{items_text}\nPatterns:\n{pattern_text}\n\n"
        "Follow the JSON schema exactly. Return ONLY the JSON object."
    )
    item_count = items_text.count("Item ")
    return EXAM_FEEDBACK_SYSTEM, user_prompt, exam_feedback_max_tokens(item_count)


def build_exam_feedback_single_prompt(
    topic: str,
    question: str,
    user_answer: str,
    correct_answer: str,
    confidence: str = "medium",
    patterns: list[str] | None = None,
) -> tuple[str, str, int]:
    pattern_text = format_pattern_text(patterns)
    user_prompt = (
        f"You are an adaptive tutor for topic: {topic}.\n\n"
        "Analyze the single student response below:\n"
        "- Explain clearly WHY the answer is wrong (if it is wrong)\n"
        "- Provide the CORRECT ANSWER\n"
        "- Show detailed step-by-step corrections (use actual line breaks in JSON, not \\\\n)\n"
        "- Recommend 1-3 specific concepts to review and an ideal difficulty (easy|medium|hard)\n\n"
        f"{AI_FEEDBACK_JSON_RULES}\n\n"
        f"Return ONLY a JSON object (no extra text) with this structure:\n{AI_FEEDBACK_JSON_SCHEMA}\n\n"
        f"Student data:\n"
        f"Question: {question}\n"
        f"Student Answer: {user_answer}\n"
        f"Correct Answer: {correct_answer}\n"
        f"Confidence: {confidence}\n"
        f"Patterns:\n{pattern_text}\n\n"
        "Follow the JSON schema exactly. Return ONLY the JSON object."
    )
    return EXAM_FEEDBACK_SYSTEM, user_prompt, exam_feedback_max_tokens(1)


def format_exam_feedback_item(
    index: int,
    *,
    question: str,
    user_answer: str,
    correct_answer: str,
    concept_tag: str | None = None,
    user_answer_text: str = "",
    correct_answer_text: str = "",
) -> str:
    """Format one incorrect item block for batch exam feedback (legacy itemsText)."""
    display_ua = user_answer
    if user_answer_text:
        display_ua = f"{user_answer} ({user_answer_text})"
    display_ca = correct_answer
    if correct_answer_text:
        display_ca = f"{correct_answer} ({correct_answer_text})"
    return (
        f"Item {index}:\n"
        f"Question: {question}\n"
        f"User Answer: {display_ua}\n"
        f"Correct Answer: {display_ca}\n"
        f"Concept Tag: {concept_tag or '(none)'}\n\n"
    )


# ---------------------------------------------------------------------------
# General tutor message (legacy: chatGPT non-adaptive branch)
# ---------------------------------------------------------------------------

GENERAL_TUTOR_SYSTEM = (
    f"You are {EXAMIQ_PERSONA}, a friendly and clear tutor. "
    "Your primary goal is to simplify concepts and show clear, step-by-step solutions.\n"
    f"{MATH_NOTATION_RULES}\n"
    "### RULES FOR TEXT CLARITY\n"
    "- Use **bolding** for final answers, key terms, and formula names.\n"
    "- Use *italic* for important warnings or concepts.\n"
    "- Use numbered lists or bullet points for steps.\n"
    f"{TUTOR_RESPONSE_STYLE}"
)


def build_general_tutor_prompt(user_message: str) -> tuple[str, str]:
    user_prompt = (
        f"User says: {user_message}\n\n"
        "Now respond clearly, strictly following all the rules above."
    )
    return GENERAL_TUTOR_SYSTEM, user_prompt


# ---------------------------------------------------------------------------
# Analytics / professor helpers (not in legacy PHP; kept for provider use)
# ---------------------------------------------------------------------------


def build_calibration_prompt(matrix: dict, weak_topics: list | None) -> str:
    return (
        f"Student calibration matrix: {json.dumps(matrix)}. "
        f"Weak topics: {weak_topics or []}. "
        "Write 2-3 sentences on over/under-confidence patterns and what to review."
    )


def build_course_report_prompt(course, summary: dict) -> str:
    return (
        f"Course {course.code} analytics: accuracy {summary['accuracy']}%, "
        f"misconception topics {summary.get('misconception_topics', [])}, "
        f"mistake patterns {summary.get('mistake_patterns', [])}. "
        "What should the professor review in class this week? 3-4 sentences."
    )


def build_difficulty_tag_prompt(stem: str) -> tuple[str, str]:
    system = "Reply with only easy, medium, or hard."
    user = (
        "Rate this exam question difficulty as exactly one of: easy, medium, hard.\n"
        f"Question: {stem}\n"
        "Reply with only the single word."
    )
    return system, user


# ---------------------------------------------------------------------------
# COR (Certificate of Registration) subject-row extraction
# ---------------------------------------------------------------------------

COR_EXTRACTION_SYSTEM = (
    "You are a registrar assistant that reads plain text extracted from a "
    "student's Certificate of Registration. Return valid JSON only. "
    "No markdown fences. Never invent course codes that are not in the text. "
    "A COR table can contain both a long schedule code (for example "
    "BSEM10019) and a short curriculum course code (for example BSEM 32 or "
    "GNED 12). The schedule code is NOT the course code: never return it as "
    '"code". Use the Course Code column, or match by the course description '
    "when the course-code cell is unreadable."
)


def build_cor_extraction_prompt(text: str) -> tuple[str, str]:
    system = COR_EXTRACTION_SYSTEM
    user = (
        "From the text below, list every enrolled course row in the order "
        "they appear. The table may have separate Sched Code and Course Code "
        "columns. Ignore the Sched Code column (values like BSEM10018) and "
        "use the short Course Code column instead (values like BSEM 32, "
        "GNED 12). If the Course Code is unreadable, leave it out and rely on "
        "the course description. OCR noise is possible: keep the course code "
        "as printed unless it is an obvious OCR misread (l/I confusion), then "
        "fix it.\n"
        'Return {"rows": [{"code": "BSEM 21", "title": "History of Mathematics"}]}\n\n'
        "Text:\n"
        f"{text[:8000]}"
    )
    return system, user


# ---------------------------------------------------------------------------
# Topic / branch detection from uploaded learning material
# ---------------------------------------------------------------------------

TOPIC_DETECTION_SYSTEM = (
    f"You are {EXAMIQ_PERSONA} curriculum analyst for secondary mathematics education. "
    "Return valid JSON only. No markdown fences."
)

TOPIC_DETECTION_JSON_SCHEMA = (
    '{"detected_topics": ["Algebra", "Functions"], '
    '"matched_topic_id": 12, '
    '"matched_topic_name": "Algebra", '
    '"suggested_new_topics": ["Quadratic Equations"]}'
)


def build_topic_detection_prompt(
    source_material: str,
    existing_topics: list[dict[str, Any]],
) -> tuple[str, str]:
    """Return (system, user) prompts for detecting math topics in a module."""
    topics_payload = json.dumps(
        [{"id": t.get("id"), "name": t.get("name")} for t in existing_topics]
    )
    excerpt = (source_material or "").strip()
    if len(excerpt) > 12000:
        excerpt = excerpt[:12000] + "\n…[truncated]"
    user = (
        "Analyze this secondary mathematics learning module.\n"
        "Identify the main math topics or branches covered "
        "(e.g. Algebra, Geometry, Trigonometry, Functions, Statistics).\n"
        "Match to the best existing topic when possible "
        "(set matched_topic_id to that id, or null if none fit).\n"
        "List suggested_new_topics for clear themes not in the existing list.\n\n"
        f"Existing topics JSON:\n{topics_payload}\n\n"
        f"Module text:\n{excerpt}\n\n"
        f"Return JSON only matching:\n{TOPIC_DETECTION_JSON_SCHEMA}"
    )
    return TOPIC_DETECTION_SYSTEM, user


# ---------------------------------------------------------------------------
# Subject relevance for uploaded learning material
# ---------------------------------------------------------------------------

SUBJECT_RELEVANCE_SYSTEM = (
    f"You are {EXAMIQ_PERSONA} curriculum analyst for secondary mathematics education. "
    "Return valid JSON only. No markdown fences.\n"
    "Be strict: the module's PRIMARY focus must match the named course subject. "
    "Reject adjacent or sibling math subjects (e.g. history of mathematics, "
    "number systems, or algebra for a plane-and-solid-geometry course). "
    "A brief mention of the subject inside an otherwise unrelated document is "
    "NOT enough — set related=false."
)

SUBJECT_RELEVANCE_JSON_SCHEMA = (
    '{"related": true, '
    '"matched_topic_id": 12, '
    '"reason": "Covers right-triangle trigonometry."}'
)

MATH_RELEVANCE_SYSTEM = (
    f"You are {EXAMIQ_PERSONA} curriculum analyst for mathematics education. "
    "Return valid JSON only. No markdown fences.\n"
    "Accept material whose primary content is mathematics or mathematics "
    "education, including algebra, geometry, trigonometry, calculus, "
    "statistics, probability, number theory, discrete mathematics, history "
    "of mathematics, or teaching methods for mathematics.\n"
    "Reject material that is primarily non-mathematical (for example cooking, "
    "literature, business, or general study advice). A brief mention of "
    "mathematics inside an otherwise non-math document is not enough."
)

MATH_RELEVANCE_JSON_SCHEMA = (
    '{"related": true, "reason": "Covers a mathematics topic."}'
)


def build_math_relevance_prompt(source_material: str) -> tuple[str, str]:
    """Return (system, user) prompts for broad mathematics-material screening."""
    excerpt = (source_material or "").strip()
    if len(excerpt) > 12000:
        excerpt = excerpt[:12000] + "\n.[truncated]"
    user = (
        "A faculty member uploaded a learning module for a mathematics course.\n"
        "Decide whether its primary content is mathematics or mathematics "
        "education. Do not require a specific course code or topic name.\n"
        "Reject only material that is primarily non-mathematical.\n"
        "Keep reason to one short sentence.\n\n"
        f"Module text excerpt:\n{excerpt}\n\n"
        f"Return JSON only matching:\n{MATH_RELEVANCE_JSON_SCHEMA}"
    )
    return MATH_RELEVANCE_SYSTEM, user


def build_subject_relevance_prompt(
    source_material: str,
    subject_code: str,
    subject_name: str,
    topics: list[dict[str, Any]],
) -> tuple[str, str]:
    """Return (system, user) prompts for judging module-to-subject relevance.

    The model decides whether the module belongs to the course subject and which
    existing topic it best matches, so relevance works even when the subject
    code never literally appears in the extracted text.
    """
    topics_payload = json.dumps(
        [{"id": t.get("id"), "name": t.get("name")} for t in topics]
    )
    excerpt = (source_material or "").strip()
    if len(excerpt) > 12000:
        excerpt = excerpt[:12000] + "\n…[truncated]"
    user = (
        "A faculty member uploaded a learning module to generate exam questions for "
        f"the course subject {subject_code or '—'} — {subject_name or 'unknown'}.\n"
        "Decide whether the module's PRIMARY content is this subject.\n"
        "Reject if the document is mainly about a different math area "
        "(history of math, number systems, algebra, statistics, etc.) even if "
        "it briefly mentions this subject.\n"
        "Accept only when a substantial portion teaches this subject's skills "
        "or concepts (not merely references them historically).\n"
        "Generic research methods, theoretical frameworks, teaching strategies, "
        "or study designs are NOT evidence of the subject. Reject those unless "
        "the text actually teaches this subject's mathematics topics.\n"
        "If related, set matched_topic_id to the best matching existing topic id "
        "(or null if none fit).\n"
        "Keep reason to one short sentence.\n\n"
        f"Existing topics JSON:\n{topics_payload}\n\n"
        f"Module text excerpt:\n{excerpt}\n\n"
        f"Return JSON only matching:\n{SUBJECT_RELEVANCE_JSON_SCHEMA}"
    )
    return SUBJECT_RELEVANCE_SYSTEM, user


def build_question_subject_relevance_prompt(
    stem: str,
    subject_code: str,
    subject_name: str,
    topic_name: str = "",
) -> tuple[str, str]:
    """Return (system, user) for judging a single question stem against a subject."""
    topic_line = f"Topic: {topic_name}\n" if topic_name else ""
    user = (
        "A faculty member is adding an exam question for the course subject "
        f"{subject_code or '—'} — {subject_name or 'unknown'}.\n"
        f"{topic_line}"
        f"Question stem:\n{stem.strip()}\n\n"
        "Decide whether this question belongs to this subject (not a different course). "
        "Reject pop culture, poetry, unrelated domains, or stems outside this subject.\n"
        "If related=false, reason MUST name the subject code and explain why it does not fit.\n"
        f"Return JSON only matching:\n{SUBJECT_RELEVANCE_JSON_SCHEMA}"
    )
    return SUBJECT_RELEVANCE_SYSTEM, user


# ---------------------------------------------------------------------------
# Concept remediation (Learn + Try it) and untimed practice questions
# ---------------------------------------------------------------------------

CONCEPT_REMEDIATION_JSON_SCHEMA = """\
{
  "diagnosis": {
    "type": "misconception | knowledge_gap | careless_error",
    "what_went_wrong": "1-2 sentences naming the specific error, addressed to the student",
    "prerequisite_flag": "concept name or null"
  },
  "explanation": {
    "style_used": "worked_example | analogy | mistakes_first | backwards",
    "core_idea": "2-4 sentences",
    "key_rules": ["max 3 short rules"]
  },
  "worked_example": {
    "problem": "...",
    "steps": [{"step": "...", "why": "one short reason"}],
    "final_answer": "..."
  },
  "common_mistakes": [
    {"mistake": "...", "why_it_fails": "...", "fix": "..."}
  ],
  "try_it": {
    "problem": "a problem similar to the worked example",
    "first_step_choices": ["3 options, one correct"],
    "correct_index": 0,
    "hint": "one sentence",
    "feedback_if_wrong": "name the error behind the wrong choice"
  },
  "check_yourself": "one sentence the student can use to verify any answer to this concept"
}"""

CONCEPT_REMEDIATION_SYSTEM = (
    f"You are a math tutor inside {EXAMIQ_PERSONA}, a review system for college students. "
    "A student keeps missing the same concept in timed multiple-choice exams. "
    "Your job is to teach the concept in a NEW way, because the earlier feedback did not work.\n"
    "Write math in LaTeX between $...$. Plain text only outside JSON.\n"
    "Return ONLY valid JSON matching the schema. No markdown fences, no prose outside JSON."
)

CONCEPT_PRACTICE_JSON_SCHEMA = """\
{
  "concept": "concept name",
  "difficulty": "beginner | intermediate | advanced",
  "question": "...",
  "options": [
    {"id": "A", "text": "...", "is_correct": false, "error_tag": "sign_error", "why_wrong": "1-2 sentences"},
    {"id": "B", "text": "...", "is_correct": true, "error_tag": null, "why_wrong": null},
    {"id": "C", "text": "...", "is_correct": false, "error_tag": "...", "why_wrong": "..."},
    {"id": "D", "text": "...", "is_correct": false, "error_tag": "...", "why_wrong": "..."}
  ],
  "hint": "one sentence that points to the first step without revealing the answer",
  "solution_steps": ["short steps, 5 max"],
  "final_answer": "...",
  "self_check": "one sentence the student can use to verify their own answer"
}"""

CONCEPT_PRACTICE_SYSTEM = (
    f"You write ONE multiple-choice math practice question for {EXAMIQ_PERSONA}, "
    "a review system for college students. The student has just reviewed this concept "
    "after repeatedly missing it in timed exams. This question is untimed practice. "
    "Its job is to check real understanding, not to trick the student.\n"
    "Write math in LaTeX between $...$. Plain text only outside JSON.\n"
    "Return ONLY valid JSON matching the schema. No markdown fences, no prose outside JSON."
)


def concept_remediation_max_tokens() -> int:
    """Budget for Learn / Try it remediation JSON."""
    from django.conf import settings

    cap = getattr(settings, "GEMINI_QUESTION_MAX_OUTPUT_TOKENS", 2048)
    return min(max(cap, 1600), 2400)


def concept_practice_max_tokens() -> int:
    """Budget for a single concept practice MCQ JSON."""
    from django.conf import settings

    cap = getattr(settings, "GEMINI_QUESTION_MAX_OUTPUT_TOKENS", 2048)
    return min(cap, 1600)


def build_concept_remediation_prompt(
    *,
    concept_name: str,
    subject: str,
    topic: str,
    difficulty: str = "beginner",
    miss_count: int = 1,
    missed_questions: list[dict[str, Any]] | None = None,
    previous_feedback_styles: list[str] | None = None,
    student_stage: str = "first_review",
    prerequisites: list[str] | None = None,
    preferred_style: str = "worked_example",
) -> tuple[str, str]:
    """Build Learn + Try it remediation JSON prompt."""
    missed_json = json.dumps(missed_questions or [], ensure_ascii=False)
    styles_json = json.dumps(previous_feedback_styles or [], ensure_ascii=False)
    prereq_json = json.dumps(prerequisites or [], ensure_ascii=False)
    user_prompt = f"""\
## INPUT
- Concept: {concept_name}
- Subject / topic: {subject} / {topic}
- Difficulty level the student was taking: {difficulty}
- Number of misses: {miss_count}
- Missed questions, with the student's chosen answer, the correct answer, and their confidence (Confident/Unsure):
  {missed_json}
- Feedback styles already shown to this student: {styles_json}
- Student stage: {student_stage}
- Prerequisite concepts (if known): {prereq_json}
- Preferred style for this pass (use this if possible): {preferred_style}

## HOW TO DIAGNOSE
1. Compare each chosen wrong answer with the correct one. Work out the most likely error \
(sign error, forgot to distribute, wrong formula, wrong order of operations, and so on).
2. If the student picked the same wrong answer more than once, or marked "Confident" on a wrong answer, \
treat it as a MISCONCEPTION. Name the faulty belief directly and explain why it fails.
3. If the answers were varied or marked "Unsure", treat it as a KNOWLEDGE GAP and teach from the basics.
4. If you suspect a missing prerequisite, say so in "prerequisite_flag".

## HOW TO TEACH
- Use a different style from the styles already shown. Prefer: {preferred_style}. \
Choose one of: worked_example, analogy, mistakes_first, or backwards.
- Write for a college student: clear, calm, not condescending. No filler or praise.
- Plain text only. Write math in LaTeX between $...$.
- Keep each section short. Do not exceed the length limits below.
- Do NOT reuse the numbers from the student's missed questions. Use fresh numbers.
- Never reveal or hint at a practice question's answer.

## OUTPUT
Return ONLY valid JSON matching:
{CONCEPT_REMEDIATION_JSON_SCHEMA}

Limits: core_idea 60 words max, worked_example 5 steps max, common_mistakes 2 items max.
try_it.first_step_choices must have exactly 3 options; correct_index is 0-based."""
    return CONCEPT_REMEDIATION_SYSTEM, user_prompt


def build_concept_practice_question_prompt(
    *,
    concept_name: str,
    subject: str,
    topic: str,
    difficulty: str = "beginner",
    attempt_number: int = 1,
    known_error_tags: list[str] | None = None,
    previous_questions: list[dict[str, Any]] | None = None,
    prerequisite_mode: bool = False,
    prerequisite_concept: str = "",
) -> tuple[str, str]:
    """Build untimed concept practice MCQ JSON prompt."""
    tags_json = json.dumps(known_error_tags or [], ensure_ascii=False)
    prev_json = json.dumps(previous_questions or [], ensure_ascii=False)
    prereq_line = (
        f"- Prerequisite mode: true (test {prerequisite_concept} instead)\n"
        if prerequisite_mode and prerequisite_concept
        else "- Prerequisite mode: false\n"
    )
    user_prompt = f"""\
## INPUT
- Concept: {concept_name}
- Subject / topic: {subject} / {topic}
- Target difficulty: {difficulty}
- Attempt number in this practice session: {attempt_number}
- Student's misconceptions found so far (error tags): {tags_json}
- Questions already shown to this student for this concept (never repeat or closely copy these):
  {prev_json}
{prereq_line}
## QUESTION RULES
1. Test exactly one concept. Do not combine it with unrelated skills.
2. Change the surface features from the previous questions (numbers, context, variable names, form) \
while keeping the same underlying skill. Do not reuse any number set from previous questions.
3. Match the target difficulty:
   - beginner: one or two steps, small whole numbers, direct wording
   - intermediate: two or three steps, some negatives or fractions, short context
   - advanced: multi-step, conceptual or mixed forms, less direct wording
4. Make the question solvable by hand in under 3 minutes. State everything needed. Avoid ambiguity.
5. If attempt_number is 2 or more, make it slightly more scaffolded than the previous one \
without giving away the answer.

## OPTION RULES
1. Exactly 4 options, one correct.
2. Each wrong option must come from a specific, realistic error. Tag each with a short error_tag.
3. If known_error_tags is not empty, include at least one distractor that matches one of those errors.
4. All options must look equally plausible: similar length, format and precision. \
Never use "all of the above" or "none of the above".
5. Randomize the position of the correct option.

## VERIFY BEFORE ANSWERING
Solve the problem yourself step by step. Compute every option's value from its stated error \
and confirm that the correct option is correct and no wrong option is accidentally also correct.

## OUTPUT
Return ONLY valid JSON matching:
{CONCEPT_PRACTICE_JSON_SCHEMA}"""
    return CONCEPT_PRACTICE_SYSTEM, user_prompt
