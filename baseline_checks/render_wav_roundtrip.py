"""The legacy audio writer records the simulated seat mix in a playable WAV."""

# A file invocation uses this checkout, just like the module entry point.
if not __package__:
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


from tempfile import TemporaryDirectory
from sonic_lab import pipeline, signals


def main():
    slot = pipeline.plan_lesson("onsite", band_pairs=[(4, 5)]).slot
    assert slot is not None and slot.verified["ok"]
    expected = signals.normalize(slot.verified["seats"][slot.seat_a]["mix"], 0.98)
    with TemporaryDirectory() as directory:
        output = pipeline.render_tracks(slot, directory)["A"]
        observed = signals.read_wav(output)
    assert len(observed) == len(expected)
    assert max(abs(got - want) for got, want in zip(observed, expected)) < 0.0001
    print("The reopened WAV matches the normalized source mix.")


if __name__ == "__main__":
    main()
