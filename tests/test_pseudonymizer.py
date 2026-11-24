from uuid import UUID

from app.services.llm.pseudonymizer import Pseudonymizer, StreamingAliasRestorer

A = UUID("00000000-0000-0000-0000-000000000001")
B = UUID("00000000-0000-0000-0000-000000000002")
C = UUID("00000000-0000-0000-0000-000000000003")
D = UUID("00000000-0000-0000-0000-000000000004")


def _pseudonymizer() -> Pseudonymizer:
    return Pseudonymizer([(C, "נועה ברק"), (A, "Dana Cohen"), (B, "Yossi Levi"), (D, "Yossi Mizrahi")])


def test_aliases_follow_id_order_and_round_trip() -> None:
    p = _pseudonymizer()
    assert p.aliases == ["R1", "R2", "R3", "R4"]
    assert (p.alias(A), p.alias(C)) == ("R1", "R3")
    assert p.staff_id("R2") == B
    assert p.staff_id("R9") is None


def test_full_names_and_unique_first_names_are_replaced() -> None:
    p = _pseudonymizer()
    assert p.pseudonymize_text("Dana Cohen and Dana are away") == "R1 and R1 are away"
    # "Yossi" is ambiguous (two residents), so it stays as written.
    assert p.pseudonymize_text("Yossi Levi, not Yossi") == "R2, not Yossi"


def test_hebrew_names_with_attached_prefixes() -> None:
    p = _pseudonymizer()
    assert p.pseudonymize_text("לנועה אין תורנות, וגם נועה ברק בחופש") == "לR3 אין תורנות, וגם R3 בחופש"


def test_restore_text_does_not_touch_longer_tokens() -> None:
    p = _pseudonymizer()
    assert p.restore_text("R1 covers ER, R12 is unknown, ABR1 is not an alias") == (
        "Dana Cohen covers ER, R12 is unknown, ABR1 is not an alias"
    )


def test_streaming_restorer_holds_back_split_aliases() -> None:
    p = Pseudonymizer([(UUID(int=i), f"Name {i}") for i in range(1, 13)])
    restorer = StreamingAliasRestorer(p)
    out = restorer.feed("On call: R") + restorer.feed("1") + restorer.feed("2 and R3") + restorer.flush()
    assert out == "On call: Name 12 and Name 3"
