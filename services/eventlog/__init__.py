"""The ordered record of what happened in a session (FR-18).

Every phase change, turn, line, floor grant, nudge and conduct action is one row
with a session-clock time. Replay, retry-the-moment and a restarted panel worker
rebuild a room from it.
"""
