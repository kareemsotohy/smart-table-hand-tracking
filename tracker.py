"""Gives every hand a stable ID, so "hand 1" stays "hand 1" across frames.

    tracker = HandTracker()
    for tracked in tracker.update(hands, frame.timestamp_ms, aspect=width / height):
        tracked.id, tracked.hand

MediaPipe returns hands in an order that can change from frame to frame, so
we match each new hand to the hands seen before:

- A hand is represented by its palm centre (the wrist and the knuckles), not
  the fingertip, because fingers move much more than the palm.
- All hands are matched together, choosing the pairing with the smallest total
  distance, not one hand at a time. Pairs further apart than max_distance
  never match.
- A hand's next position is predicted from its recent speed, which keeps IDs
  right when two hands cross.
- A hand that disappears is remembered for max_missing_ms. If it comes back
  in that time (and in the right place) it keeps its ID. Its ID is not given
  to anyone else meanwhile.
- A new hand gets the next ID: 1, 2, 3, ... An ID is never given again in one
  run (docs/message-format.md): a hand lost for longer than max_missing_ms
  that comes back is a new hand with a new ID. reset() starts again at 1.

Left or right from MediaPipe is not used: it flips too often to trust.
"""

from dataclasses import dataclass

import numpy as np

from detector import Hand

# Landmarks that make up the palm: wrist and the base of each finger.
PALM_POINTS = (0, 5, 9, 13, 17)

MAX_PREDICT_MS = 150   # never predict further ahead than this
VELOCITY_SMOOTHING = 0.5   # weight of the newest speed measurement


@dataclass(frozen=True)
class TrackedHand:
    id: int
    hand: Hand


class _Track:
    def __init__(self, hand_id, center, timestamp_ms):
        self.id = hand_id
        self.center = center
        self.velocity = np.zeros(2)   # per millisecond
        self.last_ms = timestamp_ms

    def predicted(self, timestamp_ms):
        dt = min(max(timestamp_ms - self.last_ms, 0), MAX_PREDICT_MS)
        return self.center + self.velocity * dt

    def update(self, center, timestamp_ms):
        dt = timestamp_ms - self.last_ms
        if dt > 0:
            measured = (center - self.center) / dt
            self.velocity = (VELOCITY_SMOOTHING * measured
                             + (1 - VELOCITY_SMOOTHING) * self.velocity)
        self.center = center
        self.last_ms = timestamp_ms


def palm_center(hand, aspect=1.0):
    """Palm centre as (x * aspect, y), so distances are equal in both directions.

    aspect is image width / height: a step of 0.1 across a 16:9 image is longer
    than 0.1 down it.
    """
    x, y = hand.landmarks[list(PALM_POINTS), :2].mean(axis=0)
    return np.array([x * aspect, y], dtype=np.float64)


def best_assignment(costs, unmatched_cost):
    """Pairs tracks with detections at the smallest total cost.

    costs[t][d] is the distance between track t and detection d, or None if
    they must not be matched. A detection left without a track costs
    unmatched_cost. Returns {detection: track}.

    Solved exactly with the Hungarian algorithm on a square matrix: detections
    plus one spare row per track (a track left alone costs 0), tracks plus one
    spare column per detection (leaving a detection alone costs unmatched_cost).
    Its time grows with the cube of the number of hands, so 8 hands plus
    recently lost ones take well under a millisecond; trying every pairing
    grew exponentially (16 tracks x 8 hands: half a second).
    """
    n_tracks = len(costs)
    n_dets = len(costs[0]) if costs else 0
    if not n_tracks or not n_dets:
        return {}
    forbidden = unmatched_cost * (n_dets + 1) + 1.0   # never cheaper than leaving it alone
    n = n_dets + n_tracks
    matrix = [[0.0] * n for _ in range(n)]
    for d in range(n_dets):
        for t in range(n_tracks):
            c = costs[t][d]
            matrix[d][t] = forbidden if c is None else float(c)
        for j in range(n_tracks, n):
            matrix[d][j] = float(unmatched_cost)
    column_of_row = _hungarian(matrix)
    return {d: t for d, t in enumerate(column_of_row[:n_dets])
            if t < n_tracks and costs[t][d] is not None}


def _hungarian(a):
    """Minimum-cost assignment for a square matrix. Returns the column of each row.
    (Kuhn-Munkres with potentials, O(n^3).)"""
    n = len(a)
    inf = float("inf")
    u = [0.0] * (n + 1)          # row potentials (1-based; 0 is a helper)
    v = [0.0] * (n + 1)          # column potentials
    p = [0] * (n + 1)            # p[j]: row matched to column j
    way = [0] * (n + 1)
    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = [inf] * (n + 1)
        used = [False] * (n + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = p[j0], inf, 0
            for j in range(1, n + 1):
                if not used[j]:
                    cur = a[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j], way[j] = cur, j0
                    if minv[j] < delta:
                        delta, j1 = minv[j], j
            for j in range(n + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while j0:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
    column_of_row = [0] * n
    for j in range(1, n + 1):
        column_of_row[p[j] - 1] = j - 1
    return column_of_row


class HandTracker:
    def __init__(self, max_distance=0.2, max_missing_ms=300):
        """max_distance: how far a hand may move between frames, in image heights.
        max_missing_ms: how long a lost hand keeps its ID.
        """
        self.max_distance = max_distance
        self.max_missing_ms = max_missing_ms
        self.reset()

    def reset(self):
        """Forget all hands; IDs start again at 1 (a new run)."""
        self._tracks = []
        self._next_id = 1

    def update(self, hands, timestamp_ms, aspect=1.0):
        """Returns the hands of this frame with their IDs, in the same order."""
        self._tracks = [t for t in self._tracks
                        if timestamp_ms - t.last_ms <= self.max_missing_ms]
        centers = [palm_center(h, aspect) for h in hands]

        costs = [[self._cost(t, c, timestamp_ms) for c in centers] for t in self._tracks]
        matches = best_assignment(costs, 2 * self.max_distance) if costs and centers else {}

        result = []
        for d, (hand, center) in enumerate(zip(hands, centers)):
            if d in matches:
                track = self._tracks[matches[d]]
                track.update(center, timestamp_ms)
            else:
                track = _Track(self._free_id(), center, timestamp_ms)
                self._tracks.append(track)
            result.append(TrackedHand(track.id, hand))
        return result

    def _cost(self, track, center, timestamp_ms):
        distance = float(np.linalg.norm(center - track.predicted(timestamp_ms)))
        return distance if distance <= self.max_distance else None

    def _free_id(self):
        hand_id = self._next_id
        self._next_id += 1
        return hand_id
