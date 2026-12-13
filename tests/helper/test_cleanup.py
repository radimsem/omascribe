"""Unit tests for hesitation filler and interrupted-stutter cleanup."""

from __future__ import annotations

from omascribed.cleanup import clean_transcript


def test_strips_hesitation_fillers_and_preserves_capitalization() -> None:
    assert clean_transcript("Uh, maybe we should, um, check FlowChart.") == "Maybe we should check FlowChart."
    assert clean_transcript("Um... uh, yes.") == "Yes."
    assert (
        clean_transcript("Ehm, zkontroluj faktury, hmm, po splatnosti.")
        == "Zkontroluj faktury po splatnosti."
    )


def test_strips_cutoff_stutter_fragments_but_preserves_compound_words() -> None:
    raw = "I w- would like to tr- transcribe speech-to-text with push-to-talk."
    assert clean_transcript(raw) == "I would like to transcribe speech-to-text with push-to-talk."


def test_can_be_disabled() -> None:
    raw = "Uh, w- would keep verbatim."
    assert clean_transcript(raw, enabled=False) == raw


def test_preserves_suspended_hyphens_and_uppercase_acronyms() -> None:
    assert clean_transcript("We run pre- and post-processing.") == "We run pre- and post-processing."
    assert clean_transcript("Dvou- a tříleté smlouvy.") == "Dvou- a tříleté smlouvy."
    assert clean_transcript("The HMM model converged.") == "The HMM model converged."
