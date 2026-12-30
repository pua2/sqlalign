"""The width settings and the limit they make."""

import sys
from dataclasses import dataclass


@dataclass(frozen=True)
class Width:
    """The `width` setting, with the room a deeply indented construct gets."""

    width: int = 100
    grace: int = 5
    floor: int = 60

    # `width = 0` means OFF: never break for length. It is a sentinel rather
    # than a separate boolean because the two are the same decision: a team
    # that does not wrap has no width to state, and because published guides
    # disagree so hard on the number (50/80/88/100/120) that "none of the above"
    # is a real position. GitLab's is `off`.
    OFF = 0

    def limit(self, anchor: int) -> int:
        """Effective break threshold for a construct anchored at column `anchor`.

        With the width off this is effectively infinite, so nothing wraps for
        length. Layout still breaks where the STRUCTURE says to: one select
        item per line, a clause per line, because those are not width
        decisions; only the length-driven breaks go away.
        """
        if self.width == self.OFF:
            return sys.maxsize
        deep = anchor > 0 and anchor + self.room > self.width
        return self.reach(anchor) + (self.grace if deep else 0)

    @property
    def room(self) -> int:
        """The working room a deep construct keeps: `floor`, but never more than
        the width, so a narrow width does not widen a row anchored at column 0."""
        return min(self.floor, self.width)

    def reach(self, anchor: int) -> int:
        """The last column a row anchored at `anchor` may reach without grace: the
        width, or the room `floor` columns past the anchor when that is more."""
        return max(self.width, anchor + self.room)
