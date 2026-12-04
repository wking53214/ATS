"""Multi-word phrase patterns in ats_gsa_core join their words with whitespace (S35-071).

The patterns had lost a backslash: words were joined with r"s+" (one or more letter "s") instead of r"\\s+"
(whitespace). No multi-word skill or filler phrase could match normalised text, and a word that happened to
contain the right run of "s" matched instead. These tests pin the whitespace join.
"""

from ats_gsa_core import AuditLogger, ResumeSubstanceValidator, SkillOntology, SystemConfig


def test_two_word_skill_matches_across_varied_whitespace():
    onto = SkillOntology({"Machine_Learning": ["machine learning"]})
    for text in ("machine learning", "Machine   Learning", "machine\tlearning", "machine\n  learning"):
        canon, surface, counts = onto.extract(f"Built {text} pipelines.")
        assert canon == {"Machine_Learning"}, text
        assert surface == {"Machine_Learning": {"machine learning"}}, text
        assert counts == {"machine learning": 1}, text


def test_default_multi_word_skill_is_found():
    canon, _, counts = SkillOntology().extract("Led workforce  forecasting and call routing redesign.")
    assert {"Workforce_Forecasting", "Call_Routing"} <= canon
    assert counts["workforce forecasting"] == 1
    assert counts["call routing"] == 1


def test_word_containing_ss_is_not_read_as_a_phrase():
    # Under the r"s+" join, the phrase "mis step" compiled to "miss+step", which matched the single word "misstep".
    onto = SkillOntology({"Toy": ["mis step"]})
    assert onto.extract("one misstep, then a missstep") == (set(), {}, {})
    assert onto.extract("a mis step")[0] == {"Toy"}


def _validator(filler=None):
    cls = ResumeSubstanceValidator
    if filler is not None:
        cls = type("_Validator", (ResumeSubstanceValidator,), {"FILLER_PHRASES": filler})
    return cls(AuditLogger(clock=lambda: 0.0), SkillOntology(), SystemConfig())


def test_filler_phrases_are_counted():
    report = _validator().assess("Team  player and highly\tmotivated self starter.")
    # 7 words, all three filler phrases (2 words each) found: 6 / 7.
    assert report["word_count"] == 7
    assert report["filler_ratio"] == round(6 / 7, 3)


def test_filler_phrase_not_matched_inside_a_word_with_ss():
    validator = _validator(["mis step"])
    assert validator.assess("one misstep")["filler_ratio"] == 0.0
    assert validator.assess("one mis step")["filler_ratio"] == round(2 / 3, 3)
