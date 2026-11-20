"""Shot timing from the voice: the same algorithm as phong302-pipeline make_episode.build_timeline.

Each shot lasts as long as its VO segments plus a gap after each; the twist segment gets a silent pause before
it (music muted); card shots have a fixed duration; every shot is rounded to whole frames so the cut never drifts.
"""
from __future__ import annotations


def build(shots: list[dict], speech_end: dict[str, float], *, fps: int, gap_s: float, lead_in_s: float,
          twist_segment: str | None, twist_pause_s: float) -> dict:
    frame = 1.0 / fps
    t = float(lead_in_s)
    out_shots, segs, mute = [], [], []
    cursor_f = 0
    for sh in shots:
        start = cursor_f * frame
        if sh.get("type") == "card":
            t_end = start + float(sh["duration"])
        else:
            t = max(t, start)
            for sid in sh["segments"]:
                if sid == twist_segment:
                    mute.append((t, t + twist_pause_s))
                    t += twist_pause_s
                segs.append({"id": sid, "shot": sh["id"], "start": t, "dur": speech_end[sid]})
                t += speech_end[sid] + gap_s
            t_end = t
        frames = max(1, round((t_end - start) / frame))
        out_shots.append({"id": sh["id"], "start": start, "frames": frames, "dur": frames * frame})
        cursor_f += frames
        t = cursor_f * frame
    return {"shots": out_shots, "segments": segs, "mute": mute, "total": cursor_f * frame}
