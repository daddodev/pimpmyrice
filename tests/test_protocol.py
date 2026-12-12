import pytest

from pimpmyrice.progress import ModuleProgress
from pimpmyrice.protocol import (
    CommandEvent,
    ErrorEvent,
    EventDecoder,
    Hello,
    LogEvent,
    ProgressEvent,
    ResultEvent,
    encode,
)
from pimpmyrice.results import NameListResult

EVENTS: list[CommandEvent] = [
    Hello(version="1.2.3"),
    LogEvent(record={"msg": "naïve line\nwith a newline", "level": 20}),
    ProgressEvent(progress=ModuleProgress(module="kitty", status="started")),
    ResultEvent(result=NameListResult(of="tag", names=["dark", "warm"])),
    ResultEvent(result=None),
    ErrorEvent(message="boom"),
]
STREAM = b"".join(encode(event) for event in EVENTS)


def decode(chunks: list[bytes]) -> list[CommandEvent]:
    decoder = EventDecoder()
    events = [event for chunk in chunks for event in decoder.feed(chunk)]
    decoder.close()
    return events


def test_one_chunk_round_trips() -> None:
    assert decode([STREAM]) == EVENTS


@pytest.mark.parametrize("size", [1, 7])
def test_chunks_that_split_lines_round_trip(size: int) -> None:
    # splits every event, and the multibyte "ï" too
    chunks = [STREAM[i : i + size] for i in range(0, len(STREAM), size)]
    assert decode(chunks) == EVENTS


def test_a_cut_event_is_an_error() -> None:
    decoder = EventDecoder()
    assert decoder.feed(STREAM[:-5]) == EVENTS[:-1]
    with pytest.raises(Exception, match="incomplete event"):
        decoder.close()
