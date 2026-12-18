"""Cut the raw recording to its scenes, lay Brian's narration on each, burn captions."""
import json, subprocess, sys
from pathlib import Path

HERE = Path(__file__).parent
tl = json.loads((HERE / "timeline.json").read_text())
OUT = sys.argv[1] if len(sys.argv) > 1 else "stocktrack-demo.mp4"
LEAD = 0.35  # narration starts just after the scene does

# Kept pieces of raw video: each scene minus the model-thinking cuts.
pieces, starts = [], {}
for sc in tl["scenes"]:
    a, b = sc["start"], sc["end"]
    if sc["name"] == "close":
        b = tl["end"]
    t = a
    for ca, cb in sorted(tl["cuts"]):
        if a <= ca < b:
            pieces.append((t, ca)); t = cb
    pieces.append((t, b))
    starts[sc["name"]] = a

def final_time(raw):
    """Map a raw-video time to the edited timeline."""
    acc = 0.0
    for a, b in pieces:
        if raw < a: return acc
        if raw <= b: return acc + raw - a
        acc += b - a
    return acc

# Captions: words from the ElevenLabs alignment, grouped into short lines.
def ts(x):
    h, x = divmod(x, 3600); m, s = divmod(x, 60)
    return f"{int(h):d}:{int(m):02d}:{s:05.2f}"

events = []
for sc in tl["scenes"]:
    j = json.loads((HERE / "voice" / f"{sc['name']}.json").read_text())
    al = j["alignment"]
    chars, st, en = al["characters"], al["character_start_times_seconds"], al["character_end_times_seconds"]
    words, cur, w0 = [], "", None
    for c, s0, e0 in zip(chars, st, en):
        if c == " ":
            if cur: words.append((cur, w0, last)); cur = ""
            continue
        if not cur: w0 = s0
        cur += c; last = e0
    if cur: words.append((cur, w0, last))
    off = final_time(sc["start"]) + LEAD
    line, l0 = [], None
    for i, (w, s0, e0) in enumerate(words):
        if not line: l0 = s0
        line.append(w)
        text = " ".join(line)
        brk = w[-1] in ".:?!" or (w[-1] == "," and len(text) > 22) or len(text) > 48
        if brk or i == len(words) - 1:
            nxt = words[i + 1][1] if i + 1 < len(words) else e0 + 0.4
            events.append((off + l0, off + min(nxt, e0 + 0.6), text))
            line = []

ass = ["[Script Info]", "ScriptType: v4.00+", "PlayResX: 1920", "PlayResY: 1080", "",
       "[V4+ Styles]",
       "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
       "Style: Default,Segoe UI Semibold,44,&H00FFFFFF,&H00FFFFFF,&H00262614,&HC0262614,0,0,0,0,100,100,0,0,3,18,0,2,200,200,56,1",
       "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
for a, b, t in events:
    ass.append(f"Dialogue: 0,{ts(a)},{ts(b)},Default,,0,0,0,,{t}")
(HERE / "subs.ass").write_text("\n".join(ass), encoding="utf-8")

# Video: trim + concat the pieces, scale to 1080p, burn captions.
fc, labels = [], []
for i, (a, b) in enumerate(pieces):
    fc.append(f"[0:v]trim={a:.3f}:{b:.3f},setpts=PTS-STARTPTS[v{i}]"); labels.append(f"[v{i}]")
total = sum(b - a for a, b in pieces)
fc.append("".join(labels) + f"concat=n={len(pieces)}:v=1:a=0,fps=30,scale=1920:1080:flags=lanczos,"
          f"fade=t=in:st=0:d=0.6,fade=t=out:st={total-1.0:.2f}:d=1.0,subtitles=subs.ass[vout]")
# Audio: each narration line delayed to its scene.
inputs = ["-i", "raw.webm"]
amix = []
for k, sc in enumerate(tl["scenes"], start=1):
    inputs += ["-i", f"voice/{sc['name']}.mp3"]
    d = int((final_time(sc["start"]) + LEAD) * 1000)
    fc.append(f"[{k}:a]adelay={d}|{d},aformat=channel_layouts=stereo[a{k}]"); amix.append(f"[a{k}]")
fc.append("".join(amix) + f"amix=inputs={len(amix)}:normalize=0,apad,atrim=0:{total:.3f},"
          f"loudnorm=I=-16:TP=-1.5:LRA=11[aout]")
cmd = ["ffmpeg", "-v", "error", "-y", *inputs, "-filter_complex", ";".join(fc),
       "-map", "[vout]", "-map", "[aout]", "-c:v", "libx264", "-preset", "slow", "-crf", "18",
       "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", OUT]
subprocess.run(cmd, cwd=HERE, check=True)
print(f"{OUT}: {total:.1f}s, {len(pieces)} pieces, {len(events)} captions")
for sc in tl["scenes"]:
    print(f"  {sc['name']:8} at {final_time(sc['start']):6.1f}s")
