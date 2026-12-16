"""Read-along alignment on a made-up book: anchors land where the clips really are."""
import random

from abk.readalong import Text, _monotonic, build_anchors, gaps_to_fill, time_to_offset

WORDS = ("harbor keeper lantern gull ferry timetable village winter letter hymnal sister flood "
         "morning fog bells water boat island stone rope tide salt window porch kettle bread").split()


def make_book(n_paras=300, seed=3):
    rnd = random.Random(seed)
    return [" ".join(rnd.choice(WORDS).capitalize() if i == 0 else rnd.choice(WORDS)
                     for i in range(rnd.randint(25, 70))) + "." for _ in range(n_paras)]


def test_anchors_follow_the_text():
    paras = make_book()
    text = Text(paras)
    rate = 14.0                                          # normalised chars per second of speech
    duration = text.total / rate + 30                    # 30 s of credits up front
    rnd = random.Random(7)
    clips, truth = [], []
    for k in range(60):
        off = int(text.total * (k + 0.5) / 60)
        t = 30 + off / rate
        clip = text.flat[off:off + 200]
        clip = clip.replace("lantern", "lanterns").replace("gull", "goal")   # Whisper-ish errors
        clips.append((t, clip))
        truth.append((t, off))
    clips.append((rnd.uniform(100, 500), "completely unrelated words about spaceships and engines"))
    anchors = build_anchors(text, clips, duration)
    assert len(anchors) >= 55
    for t, off in truth[5:-5:7]:
        assert abs(time_to_offset(anchors, t, text.total, duration) - off) < 40   # ~3 s of speech


def test_monotonic_drops_strays():
    found = [(10, 100, 90), (20, 200, 90), (30, 5000, 85), (40, 300, 90), (50, 400, 90)]
    assert _monotonic(found) == [(10, 100), (20, 200), (40, 300), (50, 400)]


def test_gaps_to_fill():
    extra = gaps_to_fill([0, 100, 1000], 1300, gap=120)
    ts = sorted([0, 100, 1000, 1300] + extra)
    assert max(b - a for a, b in zip(ts, ts[1:])) <= 120
    assert all(0 < x < 1300 for x in extra)


def test_time_to_offset_edges():
    a = [(100.0, 1000), (200.0, 2000)]
    assert time_to_offset(a, 150, 5000, 400) == 1500
    assert time_to_offset(a, 0, 5000, 400) == 0
    assert time_to_offset(a, 400, 5000, 400) == 5000
    assert time_to_offset([], 200, 5000, 400) == 2500
