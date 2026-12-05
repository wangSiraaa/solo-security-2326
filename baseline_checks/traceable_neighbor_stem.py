"""The classroom mix retains separately inspectable source contributions."""

# A file invocation uses this checkout, just like the module entry point.
if not __package__:
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


from math import isclose
from sonic_lab import pipeline


def main():
    slot = pipeline.plan_lesson("onsite", band_pairs=[(4, 5)]).slot
    assert slot is not None and slot.verified["ok"]
    stems = slot.verified["seats"][slot.seat_a]
    assert max(abs(value) for value in stems["nb_priv"]) > 0
    assert all(
        isclose(stems["mix"][i],
                sum(samples[i] for name, samples in stems.items() if name != "mix"),
                abs_tol=1e-9)
        for i in range(0, len(stems["mix"]), 997)
    )
    print("The verified classroom mix includes the distinct neighbouring stem.")


if __name__ == "__main__":
    main()
