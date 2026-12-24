import pytest

from fake import message
from inbox_automation import InboxError, accepted_message, client as contract

CLICKED = 100_000


class Mailbox:
    """Answers each look with the next page; an exception is a look that failed."""

    def __init__(self, *looks):
        self.looks = list(looks)

    async def messages(self, conversation, limit=20, before=None):
        found = self.looks.pop(0) if len(self.looks) > 1 else self.looks[0]
        if isinstance(found, Exception):
            raise found
        return found


@pytest.fixture(autouse=True)
def at_once(monkeypatch):
    monkeypatch.setattr(contract, "LOOK_AGAIN", 0)


async def test_an_accepted_message_is_found_in_its_conversation():
    others = [message(5, CLICKED + 5, "hello there"), message(4, CLICKED + 4, "other", True), message(1, CLICKED - 60_000, "hello there", True)]
    mailbox = Mailbox(RuntimeError("private detail"), others, [message(6, CLICKED - 900, "hello  there", True), *others])
    assert await accepted_message(mailbox, "c1", "hello\nthere", CLICKED, set()) == {"id": f"{CLICKED - 900}.m6", "created_at": None}


@pytest.mark.parametrize("look", [[], [message(1, CLICKED - 60_000, "hello", True)], [message(2, CLICKED - 5000, "hello", True)], RuntimeError("private detail")])
async def test_a_message_that_does_not_show_up_is_uncertain(look):
    with pytest.raises(InboxError) as failure:
        await accepted_message(Mailbox(look), "c1", "hello", CLICKED, {f"{CLICKED - 5000}.m2"}, within=0.02)
    assert (failure.value.code, failure.value.exit_code) == ("SUBMISSION_UNCERTAIN", 4) and "private" not in str(failure.value)
