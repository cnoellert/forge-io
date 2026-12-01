"""SMPTE timecode from a frame number (for formats that store a start frame, not a string)."""

from __future__ import annotations


def frames_to_timecode(frame: int, fps: float, *, drop_frame: bool = False) -> str:
    """Format an absolute frame number as ``HH:MM:SS:FF`` (``HH:MM:SS;FF`` drop-frame).

    ``fps`` is the clip rate; the timecode base is its nearest integer (23.976 → 24,
    29.97 → 30). Drop-frame applies only to 30- and 60-based rates (SMPTE 12M);
    it is ignored for any other base. Hours wrap at 24.
    """
    if frame < 0:
        raise ValueError(f"frame must be >= 0, got {frame}")
    base = round(fps)
    if base <= 0:
        raise ValueError(f"fps must be > 0, got {fps}")
    drop = drop_frame and base in (30, 60)
    if drop:
        dropped = 2 * (base // 30)  # frames skipped per non-tenth minute
        per_10min = base * 600 - dropped * 9
        per_min = base * 60 - dropped
        tens, rem = divmod(frame, per_10min)
        extra = 0 if rem < dropped else dropped * ((rem - dropped) // per_min)
        frame += dropped * 9 * tens + extra
    ff = frame % base
    total_s = frame // base
    ss, mm, hh = total_s % 60, (total_s // 60) % 60, (total_s // 3600) % 24
    sep = ";" if drop else ":"
    return f"{hh:02d}:{mm:02d}:{ss:02d}{sep}{ff:02d}"


__all__ = ["frames_to_timecode"]
