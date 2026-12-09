"""M10: the deterministic language signals (detect.py). Pure, no database."""

import pytest

from app.language.codes import LANGUAGE_CODES, SPOKEN
from app.language.detect import NO_SIGNAL, detect_text, explicit_request, lexicon


@pytest.mark.parametrize(
    ("text", "language"),
    [
        ("Haan ji, boliye. Parachute 500 ml chahiye.", "Hindi"),
        ("Can you send the same as last time?", "English"),
        ("मुझे Parachute के दस पीस चाहिए", "Hindi"),
        ("मला दहा पॅराशूट पाहिजे आहे", "Marathi"),
        ("எனக்கு பத்து பாராசூட் வேண்டும்", "Tamil"),
        ("నాకు పది ప్యాకెట్లు కావాలి", "Telugu"),
        ("ನನಗೆ ಹತ್ತು ಪ್ಯಾಕೆಟ್ ಬೇಕು", "Kannada"),
        ("എനിക്ക് പത്ത് പാക്കറ്റ് വേണം", "Malayalam"),
        ("મને દસ પેકેટ જોઈએ", "Gujarati"),
        ("ମୋତେ ଦଶଟା ପ୍ୟାକେଟ ଦରକାର", "Odia"),
        ("আমাৰ দহটা লাগে", "Assamese"),  # ৰ is an Assamese letter
    ],
)
def test_the_language_of_a_clear_turn_is_detected(text, language):
    assert detect_text(text).language == language


def test_one_english_word_in_hindi_is_still_hindi():
    assert detect_text("Haan ji, das piece bhej do please").language == "Hindi"
    assert detect_text("हाँ जी, दस पीस भेज दो please").language == "Hindi"


def test_product_brand_and_unit_words_are_neutral():
    assert detect_text("Parachute 500 ml, 10 pieces") == NO_SIGNAL
    assert detect_text("Saffola Gold 1 litre box") == NO_SIGNAL


@pytest.mark.parametrize("text", ["ok", "12", "Yes, confirm it.", "haan", "please"])
def test_a_turn_with_too_little_to_go_on_has_no_signal(text):
    assert detect_text(text).language is None
    assert detect_text(text).mixed is False


def test_a_code_mixed_turn_is_mixed_not_a_language():
    detection = detect_text("please send it, aur saffola bhi bhej do jaldi")
    assert detection.language is None and detection.mixed
    assert set(detection.candidates) == {"Hindi", "English"}


def test_two_scripts_both_carrying_a_signal_are_mixed():
    detection = detect_text("मुझे दस पीस चाहिए but can you send")
    assert detection.mixed and set(detection.candidates) == {"Hindi", "English"}


def test_latin_words_that_carry_no_signal_do_not_make_a_turn_mixed():
    detection = detect_text("मुझे दस चाहिए xyzzy plugh")
    assert detection.language == "Hindi" and not detection.mixed


def test_devanagari_without_marker_words_is_hindi_or_marathi():
    detection = detect_text("दस पीस")  # "ten pieces": the same in both
    assert detection.language is None and not detection.mixed
    assert set(detection.candidates) == {"Hindi", "Marathi"}


def test_bengali_script_without_assamese_letters_is_bengali_or_assamese():
    detection = detect_text("আমার দশটা লাগবে")
    assert detection.language is None and detection.candidates == ("Bengali", "Assamese")


@pytest.mark.parametrize(
    ("text", "requested"),
    [
        ("Let us talk in English please. Send 12 pieces.", "English"),
        ("Can we continue in English? Also add 6 pieces", "English"),
        ("English mein baat karo", "English"),
        ("Hindi mein bolo", "Hindi"),
        ("English please", "English"),
        ("Hindi", "Hindi"),  # the answer to "Hindi or English?"
        ("Hindi theek hai", "Hindi"),
        ("Hindi mein nahi, English mein", "English"),
        ("English please, not in Hindi", "English"),
        ("Can we talk in English instead of Hindi?", "English"),
        ("No, Hindi mein baat karo", "Hindi"),
        ("Tamil la pesunga please", "Tamil"),
        ("Telugu lo matladandi", "Telugu"),
        ("अंग्रेजी में बात करो", "English"),
        ("मराठी मध्ये बोला", "Marathi"),
        ("தமிழ்ல பேசுங்க", "Tamil"),  # a native name with a suffix, in a short turn
        ("Assamese mein bolo", "Assamese"),  # asked for, even though it cannot be spoken
    ],
)
def test_an_explicit_request_names_the_language(text, requested):
    assert explicit_request(text) == requested


@pytest.mark.parametrize(
    "text",
    [
        "English nahi aati",  # "I don't know English"
        "Hindi mein nahi",
        "Mera beta English medium school jaata hai, das piece bhejo",
        "Parachute 500 ml ke 10 piece",
        "",
    ],
)
def test_a_mention_is_not_a_request(text):
    assert explicit_request(text) is None


def test_the_lexicon_names_every_workbook_language():
    named = set(lexicon().names.values())
    assert named == set(LANGUAGE_CODES)
    assert set(LANGUAGE_CODES) - {"Assamese"} == SPOKEN


def test_no_word_is_a_marker_for_both_languages_of_a_script():
    lex = lexicon()
    assert not lex.latin["Hindi"] & lex.latin["English"]
    assert not lex.devanagari["Hindi"] & lex.devanagari["Marathi"]
    assert not (lex.latin["Hindi"] | lex.latin["English"]) & lex.neutral


@pytest.mark.parametrize(
    ("text", "language"),
    [
        # As Sarvam returned it in the first live call (Hindi speech, Devanagari script).
        ("अच्छा सुनो, मैं कहना चाह रहा हूँ कि मुझसे गुजराती में बात कीजिए।", "Gujarati"),
        ("तमिल में बात करो", "Tamil"),
        ("मराठी में बोलिए", "Marathi"),
        ("इंग्लिश में बात कीजिए", "English"),
    ],
)
def test_a_language_asked_for_in_devanagari_is_recognised(text, language):
    assert explicit_request(text) == language


def test_codemix_english_is_english():
    """Sarvam codemix returns English words in Latin script, so English is detectable."""
    assert detect_text("How many languages can you speak?").language == "English"


@pytest.mark.parametrize(
    ("text", "language"),
    [
        # Live call, 2026-12-09: a Gujarati speaker asking for Hindi in Gujarati script.
        ("Okay હિન્દીમાં બાત કરો મેરે સે.", "Hindi"),
        ("હા, હું હું છું. But હું હિન્દી બોલું છું.", "Hindi"),
        ("હિન્દીમાં વાત કરો", "Hindi"),
        ("અંગ્રેજીમાં વાત કરો", "English"),
        ("ইংরেজিতে বলুন", "English"),
        ("இந்தி", "Hindi"),
    ],
)
def test_hindi_or_english_asked_for_in_another_script_is_recognised(text, language):
    assert explicit_request(text) == language
