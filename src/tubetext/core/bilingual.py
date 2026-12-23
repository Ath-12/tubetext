"""The original and its English version side by side, matched by time.

The two tracks are cut differently: a translation often comes in blocks of half a
minute. Rows end where neither track is in the middle of a line, or as near to that as
possible. Every line is in exactly one row, so nothing is dropped.
"""

from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass

from tubetext.core.clean import ends_sentence, join, short_lines
from tubetext.core.models import Segment

SHORT_ROW, LONG_ROW = 8.0, 25.0  # seconds; a row ends at the best place in between
SLOW_SPEECH = 8
MID_SENTENCE = 1.5  # as bad as being this many seconds inside a line


@dataclass(frozen=True)
class Row:
    """What both tracks say in the same few seconds. One side can be empty."""

    start: float
    original: str
    english: str


@dataclass(frozen=True)
class _Line:
    start: float
    end: float
    text: str


class _Track:
    """The lines of one language, in the order of time and without overlaps."""

    def __init__(self, segments: Sequence[Segment]) -> None:
        # A stable sort: lines with the same time keep their order.
        parts = sorted(short_lines(segments), key=lambda part: part.start)
        self.lines: list[_Line] = []
        for position, part in enumerate(parts):
            end = part.start + (part.duration or max(len(part.text) / SLOW_SPEECH, 1.0))
            if position + 1 < len(parts):
                end = min(end, parts[position + 1].start)
            self.lines.append(_Line(part.start, max(end, part.start), part.text))
        self._starts = [line.start for line in self.lines]
        self._middles = [(line.start + line.end) / 2 for line in self.lines]
        stops = sum(ends_sentence(line.text.split()[-1]) for line in self.lines)
        self._has_stops = stops * 10 >= len(self.lines) > 0

    def before(self, time: float) -> int:
        """Return how many lines are mostly spoken before ``time``."""
        return bisect_right(self._middles, time)

    def cost(self, time: float) -> float:
        """Say how bad it is to end a row here: 0 between two sentences."""
        position = bisect_right(self._starts, time) - 1
        inside = 0.0
        if position >= 0:
            line = self.lines[position]
            inside = max(0.0, min(time - line.start, line.end - time))
        count = self.before(time)
        mid = (
            self._has_stops
            and count > 0
            and not ends_sentence(self.lines[count - 1].text.split()[-1])
        )
        return inside + (MID_SENTENCE if mid else 0.0)

    def text(self, first: int, last: int) -> str:
        """Return the text of some lines."""
        words: list[str] = []
        for line in self.lines[first:last]:
            # Only the last piece is needed to decide about the space.
            words.append(join(words[-1], line.text)[len(words[-1]) :] if words else line.text)
        return "".join(words)


def side_by_side(original: Sequence[Segment], english: Sequence[Segment]) -> list[Row]:
    """Match two tracks by time. Together the rows contain every line of both, in order.

    The lines must be tidy already, without empty ones: see ``clean_lines``.
    """
    tracks = (_Track(original), _Track(english))
    starts = sorted({line.start for track in tracks for line in track.lines})
    rows: list[Row] = []
    done = [0, 0]
    position = 0
    while position < len(starts):
        begin = starts[position]
        position = _row_end(tracks, starts, position)
        until = starts[position] if position < len(starts) else float("inf")
        counts = [track.before(until) for track in tracks]
        texts = [
            track.text(first, last) for track, first, last in zip(tracks, done, counts, strict=True)
        ]
        done = counts
        if any(texts):
            rows.append(Row(begin, texts[0], texts[1]))
    return rows


def _row_end(tracks: tuple[_Track, _Track], starts: Sequence[float], first: int) -> int:
    """Return the position in ``starts`` of the best place to end a row."""
    begin = starts[first]
    best, lowest = None, float("inf")
    for position in range(first + 1, len(starts)):
        length = starts[position] - begin
        if length > LONG_ROW and best is not None:
            break
        if length < SHORT_ROW:
            continue
        cost = sum(track.cost(starts[position]) for track in tracks)
        if cost < lowest:
            best, lowest = position, cost
        if length > LONG_ROW:
            break
    return len(starts) if best is None else best
