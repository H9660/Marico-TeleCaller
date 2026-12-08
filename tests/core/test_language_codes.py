import pytest

from app.language.codes import UnknownLanguageError, to_language_code


@pytest.mark.parametrize(
    ("name", "code"), [("Hindi", "hi"), ("English", "en"), (" Odia ", "or"), ("Assamese", "as")]
)
def test_workbook_language_names_map_to_codes(name, code):
    assert to_language_code(name) == code


def test_unknown_language_raises():
    with pytest.raises(UnknownLanguageError):
        to_language_code("Klingon")
