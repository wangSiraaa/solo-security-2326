"""Public re-cut of a verified two-class lesson: traceable stems + licenses.

Why this exists
---------------
A delivered lesson ``mix`` is a *sample-exact sum* of separable stems
(``own_priv``, ``own_mask_0..5``, ``nb_priv``, ``nb_mask_0..5``,
``noise_0..5``) -- see ``simulator.render``.  The two classes share the *same*
PUBLIC mask template but each carries its own PRIVATE (restricted) pattern.

Only ``own_mask_*`` is cleanly public (the shared chord).  ``own_priv`` is this
class's private courseware and ``nb_priv`` is the *other* class's private
content; noise is treated as non-publishable.  A file whose mixture still
carries ``nb_priv`` therefore cannot be handed to observers as the public
substitute -- you can hear the neighbouring class in it.

This module lets a producer

  * read the *actual* public and restricted stems of a real lesson,
  * build a public programme of approved, individually-licensed PUBLIC
    segments (either keeping the live timeline with silent gaps, or re-cutting
    the allowed public segments),
  * export a WAV whose every audible beat maps back to a source beat and its
    applicable licence,
  * freeze an ``as-sent`` manifest (licence snapshot + artefact hash) that is
    still verifiable after the registry later changes,
  * gate a playback page on the *current* registry so a re-pulled old link
    never releases a segment whose public licence was since withdrawn.

Element identifiers
-------------------
PUBLIC.<lesson>.b<beat>     one public chord beat   (publishable)
PRIVATE.<lesson>.<A|B>      a class's private pattern (restricted)
NOISE.<lesson>              synthetic room noise    (restricted)

Only PUBLIC components are ever placed.  A programme never reads a restricted
stem into an exported sample.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from . import pipeline, signals, simulator
from .model import N_BEATS
from .schedule import Slot

BEATLEN = simulator.BEATLEN
NB = len(simulator.BAND_CENTERS)

# A beat window is treated as audible if its RMS exceeds this (full-scale ~1).
AUDIBLE_RMS = 0.01

PUBLIC_TERMS = "shared public courseware (public-domain mask template)"
RESTRICTED_TERMS = "restricted courseware -- not for public release"


# --------------------------------------------------------------------------- #
# Licences
# --------------------------------------------------------------------------- #
@dataclass
class License:
    component: str
    holder: str
    terms: str
    status: str          # "public" (publishable) / "restricted"
    scope: str
    revision: int = 0
    note: str = ""

    @property
    def publishable(self) -> bool:
        return self.status == "public"


class LicenseRegistry:
    """Mutable registry of component licences, with snapshots for the record.

    A *snapshot* freezes the state at release time; ``as-sent`` verification
    reads the snapshot, while *playback gating* reads the live registry.  That
    separation is what keeps old archives truthful after a withdrawal while
    stopping a withdrawn segment from being served again.
    """

    def __init__(self) -> None:
        self._components: Dict[str, License] = {}
        self.revision = 0

    # -- mutation -------------------------------------------------------- #
    def register(self, license: License) -> License:
        self._components[license.component] = license
        self.revision += 1
        return license

    def register_lesson(self, lesson_id: str, public_beats: Sequence[int]
                        ) -> None:
        for beat in public_beats:
            self.register(License(
                component="PUBLIC.%s.b%d" % (lesson_id, beat),
                holder=lesson_id, terms=PUBLIC_TERMS, status="public",
                scope="public chord at source beat %d" % beat))
        for course, scope in (("A", "own private pattern (this class)"),
                              ("B", "third-party private (other class)")):
            self.register(License(
                component="PRIVATE.%s.%s" % (lesson_id, course),
                holder=lesson_id, terms=RESTRICTED_TERMS, status="restricted",
                scope=scope))
        self.register(License(
            component="NOISE.%s" % lesson_id, holder=lesson_id,
            terms=RESTRICTED_TERMS, status="restricted",
            scope="synthetic room noise"))

    def revoke(self, component: str, reason: str) -> License:
        """Withdraw a component's licence (e.g. a public segment's clearance)."""
        lic = self._components[component]
        lic.status = "withdrawn" if lic.status == "public" else lic.status
        lic.revision += 1
        lic.note = reason
        self.revision += 1
        return lic

    # -- queries --------------------------------------------------------- #
    def get(self, component: str) -> License:
        return self._components[component]

    def active_public_beats(self, lesson_id: str) -> List[int]:
        beats = []
        for comp, lic in self._components.items():
            if comp.startswith("PUBLIC.%s.b" % lesson_id) and lic.publishable:
                beats.append(int(comp.rsplit(".b", 1)[1]))
        return sorted(beats)

    def snapshot(self) -> Dict[str, Dict]:
        return {c: asdict(l) for c, l in sorted(self._components.items())}


# --------------------------------------------------------------------------- #
# Lesson source: the actual stems of one verified slot at one seat
# --------------------------------------------------------------------------- #
@dataclass
class LessonSource:
    lesson_id: str
    slot_fingerprint: str
    seat: str
    config: Tuple[str, str]
    seat_a: str
    seat_b: str
    offset: int
    priv_band: Dict[str, int]
    mask_beats: Tuple[int, ...]
    priv_beats: Tuple[int, ...]
    stems: Dict[str, List[float]]

    @property
    def public_beats(self) -> List[int]:
        return list(self.mask_beats)

    def public_beat_audio(self, beat: int) -> List[float]:
        """The public chord at a source beat: only ``own_mask_*`` bands."""
        start = beat * BEATLEN
        out = [0.0] * BEATLEN
        for f in range(NB):
            stem = self.stems["own_mask_%d" % f]
            seg = stem[start:start + BEATLEN]
            for i, x in enumerate(seg):
                out[i] += x
        return out

    def restricted_energy(self, beat: int) -> float:
        """Non-zero if the source mix at this beat carries a restricted stem."""
        start = beat * BEATLEN
        priv = sum(x * x for x in self.stems["own_priv"][start:start + BEATLEN])
        nb = sum(x * x for x in self.stems["nb_priv"][start:start + BEATLEN])
        return priv + nb


def _slot_fingerprint(slot: Slot, seat: str) -> str:
    exc = slot.exc
    canon = json.dumps({
        "config": list(slot.config), "seat": seat,
        "seat_a": slot.seat_a, "seat_b": slot.seat_b, "offset": slot.offset,
        "mask": list(exc.mask["A"]) + list(exc.mask["B"]),
        "priv": list(exc.priv["A"]) + list(exc.priv["B"]),
        "priv_band": exc.priv_band, "tail": list(exc.tail),
        "mask_level_db": exc.mask_level_db,
    }, sort_keys=True)
    return hashlib.sha256(canon.encode()).hexdigest()[:16]


def lesson_source(plan: pipeline.Plan, lesson_id: str,
                 seat: Optional[str] = None) -> LessonSource:
    """Read the actual public/restricted stems of a verified plan."""
    slot = plan.slot
    assert slot is not None and slot.verified and slot.verified["ok"]
    seat = seat or slot.seat_a
    stems = slot.verified["seats"][seat]
    # traceability guard: the mix we inherit really is the stem sum
    built = [0.0] * len(stems["mix"])
    for name, samples in stems.items():
        if name == "mix":
            continue
        for i, x in enumerate(samples):
            built[i] += x
    assert max(abs(a - b) for a, b in zip(built, stems["mix"])) < 1e-9

    roles = slot.exc.roles("A")
    mask = tuple(b for b, r in roles.items() if r == "mask")
    priv = tuple(b for b, r in roles.items() if r == "priv")
    return LessonSource(
        lesson_id=lesson_id, slot_fingerprint=_slot_fingerprint(slot, seat),
        seat=seat, config=tuple(slot.config), seat_a=slot.seat_a,
        seat_b=slot.seat_b, offset=slot.offset,
        priv_band=dict(slot.exc.priv_band), mask_beats=mask, priv_beats=priv,
        stems={k: list(v) for k, v in stems.items()})


# --------------------------------------------------------------------------- #
# Public programme
# --------------------------------------------------------------------------- #
@dataclass
class Placement:
    dest_beat: int
    source_beat: int
    component: str          # the PUBLIC component that licenses this segment
    stems: Tuple[str, ...]  # source stems read (always own_mask_* only)
    license: Dict           # licence state frozen at send

    def to_dict(self) -> Dict:
        return asdict(self)


@dataclass
class Manifest:
    program_id: str
    lesson_id: str
    slot_fingerprint: str
    strategy: str
    placements: List[Placement]
    rests: List[int]
    wav_sha256: str
    norm_gain: float
    registry_revision: int
    license_snapshot: Dict[str, Dict]
    created_session: str

    def to_dict(self) -> Dict:
        return {
            "program_id": self.program_id, "lesson_id": self.lesson_id,
            "slot_fingerprint": self.slot_fingerprint,
            "strategy": self.strategy,
            "placements": [p.to_dict() for p in self.placements],
            "rests": list(self.rests), "wav_sha256": self.wav_sha256,
            "norm_gain": self.norm_gain,
            "registry_revision": self.registry_revision,
            "license_snapshot": self.license_snapshot,
            "created_session": self.created_session,
        }

    def used_components(self) -> List[str]:
        return [p.component for p in self.placements]


def _quantize(samples: Sequence[float]) -> List[float]:
    """Apply the same 16-bit rounding ``signals.write_wav``/``read_wav`` use,
    so the manifest hash is stable across a write -> reopen round-trip."""
    out = []
    for s in samples:
        v = int(round(max(-1.0, min(1.0, s)) * 32767)) / 32767.0
        out.append(v)
    return out


def _audio_sha(samples: Sequence[float]) -> str:
    # hash the quantised samples (quantisation-independent of float path)
    payload = "|".join("%.9f" % s for s in _quantize(samples)).encode()
    return hashlib.sha256(payload).hexdigest()


def build_public_program(source: LessonSource, registry: LicenseRegistry,
                         strategy: str = "preserve",
                         allow_fallback: bool = True,
                         program_id: str = "public-A",
                         created_session: str = "demo"
                         ) -> Tuple[List[float], Manifest, float]:
    """Assemble a public-only timeline of length ``N_BEATS``.

    ``strategy="preserve"`` keeps every public source beat at its own
    destination beat and leaves its private beats (and the other class's)
    silent -- the live timeline with gaps.

    ``strategy="rearrange"`` re-cuts the still-licensed public segments into
    the public beat positions (used when a segment's licence was withdrawn).

    Only the PUBLIC chord (``own_mask_*``) is ever read.  ``allow_fallback``
    lets a destination whose own segment is not licensed borrow another
    licensed public segment; without it, such a beat is left as a gap and the
    teaching promise may fail ``check_promise``.
    """
    if strategy not in ("preserve", "rearrange"):
        raise ValueError("strategy must be 'preserve' or 'rearrange'")
    active = registry.active_public_beats(source.lesson_id)
    if not active:
        raise ValueError("no licensed public segments remain for this lesson")

    timeline = [0.0] * (N_BEATS * BEATLEN)
    placements: List[Placement] = []
    rests: List[int] = []

    for dest in source.public_beats:
        if strategy == "preserve" and dest in active:
            src = dest
        elif strategy == "rearrange":
            # cycle the licensed public segments through the public slots
            src = active[len(placements) % len(active)]
        elif allow_fallback:
            src = active[0]              # borrow a still-licensed public beat
        else:
            rests.append(dest)            # leave a gap rather than fall back
            continue

        comp = "PUBLIC.%s.b%d" % (source.lesson_id, src)
        lic = registry.get(comp)
        if not lic.publishable:
            raise ValueError("refusing restricted/withdrawn component %s" % comp)
        audio = source.public_beat_audio(src)
        base = dest * BEATLEN
        for i, x in enumerate(audio):
            timeline[base + i] += x
        placements.append(Placement(
            dest_beat=dest, source_beat=src, component=comp,
            stems=tuple("own_mask_%d" % f for f in range(NB)),
            license=asdict(lic)))

    for b in range(N_BEATS):
        if b not in source.public_beats:
            rests.append(b)

    peak = max((abs(x) for x in timeline), default=0.0)
    gain = (0.98 / peak) if peak > 0 else 1.0
    norm = [x * gain for x in timeline]

    manifest = Manifest(
        program_id=program_id, lesson_id=source.lesson_id,
        slot_fingerprint=source.slot_fingerprint, strategy=strategy,
        placements=placements, rests=sorted(rests),
        wav_sha256=_audio_sha(norm), norm_gain=gain,
        registry_revision=registry.revision,
        license_snapshot=registry.snapshot(),
        created_session=created_session)
    return norm, manifest, gain


def reconstruct(source: LessonSource, manifest: Manifest) -> List[float]:
    """Rebuild the exported timeline from the manifest's source references."""
    timeline = [0.0] * (N_BEATS * BEATLEN)
    for p in manifest.placements:
        audio = source.public_beat_audio(p.source_beat)
        base = p.dest_beat * BEATLEN
        for i, x in enumerate(audio):
            timeline[base + i] += x
    return [x * manifest.norm_gain for x in timeline]


# --------------------------------------------------------------------------- #
# Verification
# --------------------------------------------------------------------------- #
def check_promise(source: LessonSource, manifest: Manifest) -> Dict[str, object]:
    """Does the programme deliver the original teaching promise?

    The promise is the shared PUBLIC melody: every public teaching beat must
    be covered by a licensed public segment, and no restricted stem may
    surface on an audible beat.  Both "keep the timeline" and "re-cut the
    allowed segments" satisfy it as long as coverage is complete.
    """
    covered = sorted({p.dest_beat for p in manifest.placements})
    required = sorted(source.public_beats)
    missing = [b for b in required if b not in covered]
    allowed = {"own_mask_%d" % f for f in range(NB)}
    restricted = [p.dest_beat for p in manifest.placements
                  if any(s not in allowed for s in p.stems)]
    return {
        "required_public_beats": required,
        "covered_public_beats": covered,
        "missing": missing,
        "restricted_read": restricted,
        "promise_met": not missing and not restricted,
    }


def mixed_file_is_public(wav_samples: Sequence[float], source_key: LessonSource
                         ) -> Dict[str, object]:
    """Is a raw delivered mixed file a lawful public substitute?

    It is not: the lesson ``mix`` carries the OTHER class's private stem
    (``nb_priv``), which is audible above the noise floor on the
    neighbour-class private beats.  This quantifies that so a producer never
    hands the raw mix over as the public cut.
    """
    leaks = []
    for beat in range(N_BEATS):
        nb = source_key.stems["nb_priv"][beat * BEATLEN:(beat + 1) * BEATLEN]
        rms = (sum(x * x for x in nb) / len(nb)) ** 0.5 if nb else 0.0
        if rms > AUDIBLE_RMS:
            leaks.append({"beat": beat, "nb_priv_rms": round(rms, 4)})
    return {"carries_neighbour_private": bool(leaks), "audible_leaks": leaks,
            "usable_as_public": not leaks}


def verify_as_sent(source: LessonSource, manifest: Manifest,
                   wav_samples: Sequence[float]) -> Dict[str, object]:
    """Verify the *archived* artefact against its frozen manifest.

    Checks: (1) artefact hash matches, (2) every audible destination beat
    traces to a manifest placement whose component was public **in the
    snapshot**, (3) the reconstruction from source references matches the
    reopened audio, (4) silent beats are silent, (5) no restricted stem was
    read.  Uses the snapshot, never the live registry -- so a later
    withdrawal does not falsify the record.
    """
    snap = manifest.license_snapshot
    used = manifest.used_components()
    lic_ok = all(snap.get(c, {}).get("status") == "public" for c in used)
    hash_ok = _audio_sha(wav_samples) == manifest.wav_sha256

    rebuilt = reconstruct(source, manifest)
    recon_ok = all(abs(a - b) < 1e-4 for a, b in zip(wav_samples, rebuilt))

    placed = {p.dest_beat for p in manifest.placements}
    audible = [b for b in range(N_BEATS)
               if signals.mean_square(wav_samples, b * BEATLEN, BEATLEN)
               > AUDIBLE_RMS ** 2]
    trace_ok = all(b in placed for b in audible)
    gaps_ok = all(b not in audible for b in manifest.rests)

    promise = check_promise(source, manifest)
    return {
        "hash_ok": hash_ok, "license_as_sent_ok": lic_ok,
        "reconstruction_ok": recon_ok,
        "audible_beats": audible,
        "traceable_ok": trace_ok, "gaps_silent_ok": gaps_ok,
        "promise_met": promise["promise_met"],
        "ok": (hash_ok and lic_ok and recon_ok and trace_ok and gaps_ok
               and promise["promise_met"]),
    }


def publish_gate(manifest: Manifest, registry: LicenseRegistry
                 ) -> Dict[str, object]:
    """May this programme be served *now*?  Reads the live registry.

    A re-pulled old link is blocked if any component it used has since lost
    its public licence, even though the archived copy remains verifiable.
    """
    active = set(registry.active_public_beats(manifest.lesson_id))
    blocked = []
    for p in manifest.placements:
        if p.source_beat not in active:
            blocked.append(p.component)
    return {"allowed": not blocked, "blocked_components": sorted(set(blocked))}


# --------------------------------------------------------------------------- #
# Playback page
# --------------------------------------------------------------------------- #
@dataclass
class PlaybackPage:
    page_id: str
    manifest: Manifest
    status: str = "live"        # "live" / "withdrawn"
    reason: str = ""

    def disable(self, reason: str) -> None:
        self.status = "withdrawn"
        self.reason = reason


def serve(page: PlaybackPage, registry: LicenseRegistry,
          source: LessonSource, wav_samples: Sequence[float]) -> Dict[str, object]:
    """Resolve a playback address under the *current* permissions.

    * page withdrawn downstream -> ``status="withdrawn"``, no audio released;
    * page live but a used segment's licence was withdrawn -> ``status="blocked"``
      (a re-pulled old link must not release later-invalid material);
    * otherwise ``status="live"`` with the matching archived artefact.
    The archive's ``as_sent`` verification is always reported, so the old
    record stays checkable.
    """
    archive = verify_as_sent(source, page.manifest, wav_samples)
    if page.status == "withdrawn":
        return {"page_id": page.page_id, "status": "withdrawn",
                "url_active": False, "reason": page.reason,
                "as_sent": archive, "released_sha256": None}
    gate = publish_gate(page.manifest, registry)
    if not gate["allowed"]:
        return {"page_id": page.page_id, "status": "blocked",
                "url_active": False, "reason": "licence withdrawn after send",
                "blocked_components": gate["blocked_components"],
                "as_sent": archive, "released_sha256": None}
    if not archive["ok"]:
        return {"page_id": page.page_id, "status": "invalid",
                "url_active": False, "reason": "archive failed verification",
                "as_sent": archive, "released_sha256": None}
    return {"page_id": page.page_id, "status": "live", "url_active": True,
            "reason": "", "as_sent": archive,
            "released_sha256": page.manifest.wav_sha256}
