"""The stripping function: names, pronouns and photos never reach the embedder."""
import pytest

from recruiting_context_layer.matching import strip_identity

NAMES = ["Zara Caldwell", "Zara", "Lara Fontaine"]


def test_names_and_name_parts_removed_with_possessives():
    out = strip_identity("Zara Caldwell's team shipped it. Caldwell agrees; zara too.", NAMES)
    for bad in ("Zara", "Caldwell", "zara"):
        assert bad.lower() not in out.lower()
    assert "team shipped it" in out


@pytest.mark.parametrize("pron", ["he", "She", "him", "her", "his", "hers", "they", "them", "their", "himself", "herself", "Mr.", "Ms", "Mx"])
def test_pronouns_and_honorifics_removed(pron):
    out = strip_identity(f"Yesterday {pron} led the migration to the cloud.")
    assert pron.lower().rstrip(".") not in out.lower().replace("the", "").split()
    assert "led the migration" in out


def test_job_words_containing_pronoun_letters_survive():
    out = strip_identity("Her thesis. Other theme: the hero, then therapy and ashes.")
    assert "theme" in out and "hero" in out and "therapy" in out and "ashes" in out


def test_photo_references_removed():
    text = ("See my headshot at https://cdn.example.org/me/zz.jpg and ![profile](x.png). "
            "<img src='a.png'> [photo: me] Attached is a selfie and profile picture. Ran a 40-person org.")
    out = strip_identity(text)
    for bad in ("headshot", "jpg", "png", "<img", "photo", "selfie", "picture"):
        assert bad not in out.lower()
    assert "Ran a 40-person org" in out


def test_contact_identifiers_and_greeting_signoff_removed():
    text = ("Hi Lara,\n\nMy number is +1-555-5590 and zara@silverpartners.com, "
            "https://www.linkedin.com/in/zara-caldwell-1390.\nI run data platforms.\n\nBest,\nZara Caldwell")
    out = strip_identity(text, NAMES)
    for bad in ("Lara", "555", "@", "linkedin", "Best", "Caldwell"):
        assert bad not in out
    assert "I run data platforms" in out


def test_no_names_given_still_strips_pronouns_and_is_idempotent():
    once = strip_identity("She said that he would call them back.")
    assert once == strip_identity(once)
    assert "said that would call back" in " ".join(once.split())


def test_empty_names_ignored():
    assert strip_identity("Plain text", ["", "  "]) == "Plain text"
