#!/usr/bin/env python3
"""Public re-cut demo for a two-class lesson that shares a room.

Reads the *actual* public and restricted stems of a verified lesson, builds a
public-only programme of approved, individually-licensed PUBLIC segments, and
walks the licensing lifecycle the screening desk needs:

  1. a fully-licensed exhibition (keep-the-timeline strategy with silent gaps);
  2. after one public segment's clearance is withdrawn, re-make the SAME
     programme from the still-licensed segments (re-arrange strategy);
  3. then withdraw the downstream publishing permission and check that the
     playback address is dead while the archived copy still verifies as-sent.

The raw delivered ``mix`` is *not* usable as the public substitute: it audibly
contains the other class's private stem.  Only the shared public chord is
assembled.  All synthetic and offline; deterministic.
"""

import json
import os
import sys

from sonic_lab import pipeline, public_program as pp, signals


def _dump(path, obj):
    with open(path, "w") as fh:
        json.dump(obj, fh, indent=2, default=str)


def _audible(samples):
    return [b for b in range(16)
            if signals.mean_square(samples, b * pp.BEATLEN, pp.BEATLEN)
            > pp.AUDIBLE_RMS ** 2]


def main(out_dir="out/public"):
    os.makedirs(out_dir, exist_ok=True)
    report = {}

    # --- read the real lesson's public / restricted stems ----------------- #
    plan = pipeline.plan_lesson("onsite", band_pairs=[(4, 5)])
    src = pp.lesson_source(plan, "lesson-onsite-A")
    report["source"] = {
        "lesson_id": src.lesson_id, "seat": src.seat,
        "slot_fingerprint": src.slot_fingerprint,
        "config": list(src.config), "seats": [src.seat_a, src.seat_b],
        "public_beats": src.public_beats, "private_beats": list(src.priv_beats),
        "priv_band": src.priv_band,
    }
    report["raw_mix_audit"] = pp.mixed_file_is_public(src.stems["mix"], src)

    reg = pp.LicenseRegistry()
    reg.register_lesson(src.lesson_id, src.public_beats)

    # --- 1) fully-licensed exhibition: keep the timeline with gaps -------- #
    wav1, man1, _ = pp.build_public_program(
        src, reg, strategy="preserve", program_id="program-A-v1",
        created_session="morning-rehearsal")
    v1 = pp.verify_as_sent(src, man1, wav1)
    p1 = pp.PlaybackPage("page-progA", man1)
    s1 = pp.serve(p1, reg, src, wav1)
    signals.write_wav(os.path.join(out_dir, "program_A_with_all_public.wav"), wav1)
    _dump(os.path.join(out_dir, "manifest_A_v1.json"), man1.to_dict())
    report["phase1_full_licence"] = {
        "strategy": man1.strategy,
        "placements": [(p.dest_beat, p.source_beat) for p in man1.placements],
        "rests": man1.rests, "audible": _audible(wav1),
        "promise": pp.check_promise(src, man1), "as_sent_ok": v1["ok"],
        "page_status": s1["status"], "url_active": s1["url_active"],
    }

    # --- 2) one public segment's clearance is withdrawn, re-make same ----- #
    revoked_beat = 10
    reg.revoke("PUBLIC.%s.b%d" % (src.lesson_id, revoked_beat),
               "rights holder pulled clearance for beat %d" % revoked_beat)
    report["withdrawn_component"] = "PUBLIC.%s.b%d" % (src.lesson_id, revoked_beat)

    # Re-pulling the old link must now be blocked (live registry)
    s1_again = pp.serve(p1, reg, src, wav1)
    report["phase2_old_link_after_withdrawal"] = {
        "status": s1_again["status"], "url_active": s1_again["url_active"],
        "blocked_components": s1_again.get("blocked_components"),
        "archive_still_verifies": s1_again["as_sent"]["ok"],
    }

    # Re-do the same programme from the licensed segments
    wav2, man2, _ = pp.build_public_program(
        src, reg, strategy="rearrange", program_id="program-A-v2",
        created_session="redo-after-withdrawal")
    v2 = pp.verify_as_sent(src, man2, wav2)
    p2 = pp.PlaybackPage("page-progA-v2", man2)
    s2 = pp.serve(p2, reg, src, wav2)
    signals.write_wav(os.path.join(out_dir, "program_A_recut.wav"), wav2)
    _dump(os.path.join(out_dir, "manifest_A_v2.json"), man2.to_dict())
    report["phase2_recut"] = {
        "strategy": man2.strategy,
        "placements": [(p.dest_beat, p.source_beat) for p in man2.placements],
        "used_components": man2.used_components(),
        "audible": _audible(wav2),
        "promise": pp.check_promise(src, man2), "as_sent_ok": v2["ok"],
        "page_status": s2["status"], "url_active": s2["url_active"],
    }

    # --- 3) withdraw downstream publishing permission --------------------- #
    p2.disable("downstream publisher authority revoked")
    s3 = pp.serve(p2, reg, src, wav2)
    report["phase3_downstream_revoked"] = {
        "status": s3["status"], "url_active": s3["url_active"],
        "reason": s3["reason"], "archive_still_verifies": s3["as_sent"]["ok"],
        "released_sha256": s3["released_sha256"],
    }

    _dump(os.path.join(out_dir, "report_public.json"), report)

    # console summary
    print("=== PUBLIC RE-CUT ===")
    ra = report["raw_mix_audit"]
    print(f"raw mix usable as public substitute: {ra['usable_as_public']} "
          f"(neighbour private audible on beats {[x['beat'] for x in ra['audible_leaks']]})")
    ph1 = report["phase1_full_licence"]
    print(f"phase 1 keep-timeline : audible {ph1['audible']} "
          f"promise={ph1['promise']['promise_met']} as_sent={ph1['as_sent_ok']} "
          f"page={ph1['page_status']}")
    p2r = report["phase2_old_link_after_withdrawal"]
    print(f"phase 2 old link      : {p2r['status']} "
          f"(blocked {p2r['blocked_components']}) archive={p2r['archive_still_verifies']}")
    ph2 = report["phase2_recut"]
    print(f"phase 2 re-cut same   : audible {ph2['audible']} "
          f"promise={ph2['promise']['promise_met']} as_sent={ph2['as_sent_ok']} "
          f"page={ph2['page_status']}")
    ph3 = report["phase3_downstream_revoked"]
    print(f"phase 3 downstream rev: {ph3['status']} url_active={ph3['url_active']} "
          f"archive={ph3['archive_still_verifies']}")
    print(f"Report: {os.path.join(out_dir, 'report_public.json')}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "out/public"))
