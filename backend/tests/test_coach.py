from app.coach import display, fallback_text, pop_sentences, validate


def test_split_never_breaks_inside_brackets():
    s, rest = pop_sentences("Play [[Nf3]]. Then [[O-O]] is")
    assert s == ["Play [[Nf3]]. "] and rest == "Then [[O-O]] is"


def test_validator():
    allowed = {"Nf3", "Nc6"}
    assert validate("Try [[Nf3]] and [[Nc6]].", allowed) == []
    assert validate("Try [[Nxe5+]].", allowed) == ["Nxe5"]     # bracketed, not in facts
    assert validate("Then Bb5 is strong.", allowed) == ["Bb5"]  # unbracketed piece move is still caught
    assert display("Try [[Nf3]].") == "Try Nf3."


def test_rule_fallback_actions_are_limited_to_engine_facts():
    facts = {
        "eval": {"summary": "White is clearly better", "pawns_white_pov": 1.25, "mate_in": None},
        "hanging": [{"color": "black", "piece": "queen", "square": "d8", "reason": "undefended"}],
        "checks_in_lines": ["Qh5+"],
        "side_to_move": "white",
        "top_lines": [{"moves": ["Nf3", "Nc6"]}],
    }

    assert "black queen on d8 is undefended" in fallback_text(facts, "llm_credits_exhausted", "threats")
    assert "Nf3 Nc6" in fallback_text(facts, "llm_daily_limit", "plan")
    answer = fallback_text(facts, "llm_daily_limit", "who_better")
    assert "White is clearly better" in answer
    assert "No LLM response" in answer