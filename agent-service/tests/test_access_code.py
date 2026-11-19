from app.safety.access_code import access_code_matches


def test_matches_only_the_exact_code():
    assert access_code_matches("open-sesame", "open-sesame")
    assert not access_code_matches("open-sesam", "open-sesame")
    assert not access_code_matches("", "open-sesame")


def test_empty_expected_code_never_matches():
    assert not access_code_matches("", "")


def test_non_ascii_input_is_rejected_not_an_error():
    assert not access_code_matches("ключ", "open-sesame")
