"""Play-along coach state: the song's chord at the current position against the chord being played.

Pure logic, no audio or network: coach_server.py feeds it chords and song
positions and serves its snapshots.
"""

import bisect

from chords import NO_CHORD, NOTE_NAMES

# The chord detector reports a chord about 0.3 s after it is played (a 171 ms
# frame and 3 stable frames), so a played chord is compared with the song's
# chords over this window around the current position.
MATCH_BEFORE_S = 0.8
MATCH_AFTER_S = 0.2
# A song position older than this is stale: the track stopped or changed.
POSITION_TTL_S = 4.0
# Two alignments in a row must agree within this to be taken: a guitar alone
# can match the record's solo-guitar intro once, not twice in step.
AGREE_S = 0.3


def root_and_quality(name):
    """("F", "") for F, ("C#", "m") for C#m, ("E", "5") for E5."""
    root = name[:2] if name[:2] in NOTE_NAMES else name[:1]
    if root not in NOTE_NAMES:
        raise ValueError(f"not a chord name: {name}")
    return root, name[len(root):]


def chords_match(song, played):
    """Same root, and no major/minor clash. A power chord matches the major and the minor triad on its root."""
    if NO_CHORD in (song, played):
        return False
    (sr, sq), (pr, pq) = root_and_quality(song), root_and_quality(played)
    return sr == pr and (sq == pq or "5" in (sq, pq))


class Chart:
    """A song's chord segments: [{"start", "end", "chord"}], sorted by start."""

    def __init__(self, segments):
        self.segments = sorted(segments, key=lambda s: s["start"])
        self.starts = [s["start"] for s in self.segments]

    def at(self, t):
        i = bisect.bisect_right(self.starts, t) - 1
        if i < 0 or t >= self.segments[i]["end"]:
            return NO_CHORD
        return self.segments[i]["chord"]

    def between(self, a, b):
        """Chords sounding at any time in [a, b]."""
        out = {self.at(a)}
        lo, hi = bisect.bisect_left(self.starts, a), bisect.bisect_right(self.starts, b)
        out.update(s["chord"] for s in self.segments[lo:hi])
        return out

    def next_change(self, t):
        """(chord, seconds until it starts) for the next segment with a different chord, or None."""
        now = self.at(t)
        for s in self.segments[bisect.bisect_right(self.starts, t):]:
            if s["chord"] != now:
                return s["chord"], s["start"] - t
        return None


class Coach:
    def __init__(self, title, chart):
        self.title = title
        self.chart = chart
        self.anchor = None          # (song seconds, clock seconds) of the last accepted alignment
        self.candidate = None       # the last alignment, accepted or not
        self.played = NO_CHORD
        self.checked = 0
        self.matched = 0

    def offer_position(self, song_s, clock_s):
        """An alignment result: taken when it agrees with the one before it."""
        previous, self.candidate = self.candidate, (song_s, clock_s)
        if previous is not None and abs(song_s - (previous[0] + clock_s - previous[1])) <= AGREE_S:
            self.set_position(song_s, clock_s)

    def set_position(self, song_s, clock_s):
        previous = self.position(clock_s)
        if previous is None or song_s < previous - 5.0:
            # a new play of the track
            self.checked = self.matched = 0
        self.anchor = (song_s, clock_s)

    def position(self, clock_s):
        if self.anchor is None or clock_s - self.anchor[1] > POSITION_TTL_S:
            return None
        return self.anchor[0] + (clock_s - self.anchor[1])

    def set_played(self, chord):
        self.played = chord

    def tick(self, clock_s):
        """Snapshot for the UI; counts one check when both the song and the player have a chord."""
        pos = self.position(clock_s)
        if pos is None:
            return {"title": self.title, "position": None, "song": None, "next": None,
                    "played": self.played, "match": None, "checked": self.checked, "matched": self.matched}
        song = self.chart.at(pos)
        nxt = self.chart.next_change(pos)
        match = None
        if song != NO_CHORD and self.played != NO_CHORD:
            window = self.chart.between(pos - MATCH_BEFORE_S, pos + MATCH_AFTER_S)
            match = any(chords_match(c, self.played) for c in window)
            self.checked += 1
            self.matched += int(match)
        return {
            "title": self.title,
            "position": round(pos, 2),
            "song": song,
            "next": {"chord": nxt[0], "in": round(nxt[1], 1)} if nxt else None,
            "played": self.played,
            "match": match,
            "checked": self.checked,
            "matched": self.matched,
        }
