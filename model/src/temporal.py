from collections import Counter, defaultdict, deque


class EventFilter:
    """
    Turns per-frame predictions into alerts using a majority vote.

    Look at the last `window_frames` predictions of a student. If at least
    `vote_ratio` of them are the same non-normal behavior, fire ONE alert,
    then stay silent for that student for `cooldown_frames`.
    A few noisy frames (left, left, right, left, left) do not break the vote.
    """

    def __init__(self, window_frames=20, vote_ratio=0.8, cooldown_frames=90):
        self.window_frames = window_frames
        self.vote_ratio = vote_ratio
        self.cooldown_frames = cooldown_frames
        self.history = defaultdict(lambda: deque(maxlen=window_frames))
        self.cooldown = defaultdict(int)

    def update(self, track_id, behavior, confidence=1.0):
        """Return (behavior, mean_confidence) when an alert fires, otherwise None."""
        window = self.history[track_id]
        window.append((behavior, confidence))
        self.cooldown[track_id] = max(0, self.cooldown[track_id] - 1)

        if len(window) < self.window_frames or self.cooldown[track_id] > 0:
            return None

        votes = Counter(label for label, _ in window if label != "normal")
        if not votes:
            return None

        winner, count = votes.most_common(1)[0]
        if count / self.window_frames < self.vote_ratio:
            return None

        self.cooldown[track_id] = self.cooldown_frames
        confidences = [c for label, c in window if label == winner]
        return winner, sum(confidences) / len(confidences)

    def reset(self):
        self.history.clear()
        self.cooldown.clear()
