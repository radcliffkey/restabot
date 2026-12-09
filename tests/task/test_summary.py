from types import SimpleNamespace

import pytest

from restabot.model import DailySummary
from restabot.task.summary import summary_from_response


def test_summary_from_response_uses_plain_text() -> None:
    response = SimpleNamespace(text='  # Menu\n- soup  ', candidates=[])

    summary = summary_from_response(response)

    assert summary == DailySummary(text='# Menu\n- soup')


@pytest.mark.parametrize(
    ('text', 'candidates', 'finish_reason'),
    [
        ('', [SimpleNamespace(finish_reason='MAX_TOKENS')], 'MAX_TOKENS'),
        ('   ', [SimpleNamespace(finish_reason='MAX_TOKENS')], 'MAX_TOKENS'),
        (None, None, None),
    ],
)
def test_summary_from_response_rejects_empty_text(
    text: str | None,
    candidates: list[SimpleNamespace] | None,
    finish_reason: str | None,
) -> None:
    response = SimpleNamespace(text=text, candidates=candidates)

    with pytest.raises(ValueError, match=f'finish_reason={finish_reason}'):
        summary_from_response(response)
