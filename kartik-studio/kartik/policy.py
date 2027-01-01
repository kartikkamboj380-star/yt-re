"""Safety policy for Kartik Studio.

This module is the single place where the project's non-negotiable rules live,
so that every feature module enforces them the same way and the tests can
prove they are enforced.  The rules exist because this tool works on other
people's platforms and on copyrighted media:

1. Only media the operator owns or is authorised to edit may be modified.
2. Originals are never overwritten or deleted (see ``kartik.workspace``).
3. No capability may be used to evade copyright detection, DRM, access
   controls, rate limits, or platform restrictions.
4. No network access, no credential handling, no telemetry, no publishing.
   "Upload" in this project means *hand off a finished local file*.
5. YouTube is not affiliated with or endorsing this project.  Nothing here may
   present itself as an official YouTube/Google client.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .errors import OwnershipNotAttested, PolicyViolation

#: Text the operator must tick to say "I may legally edit this media".
ATTESTATION_HELP = (
    "Pass --i-own-or-am-authorized after confirming that you own this media or "
    "have the rights holder's permission to edit it. Kartik Studio only brands, "
    "re-encodes, or normalises media you are allowed to modify."
)

DISCLAIMER_UNOFFICIAL = (
    "Kartik Studio is an unofficial, independently maintained project. It is not "
    "affiliated with, endorsed by, or sponsored by YouTube, Google LLC, or any "
    "rights holder, and it does not use private YouTube systems."
)

DISCLAIMER_RIGHTS = (
    "This rights review is an advisory similarity check against reference files "
    "you supplied locally. It is not YouTube Content ID, it is not a legal "
    "opinion, and it cannot predict whether YouTube will issue a claim or a "
    "strike. A similarity alert does not by itself establish ownership, "
    "permission, fair use, or infringement."
)

#: Operations that exist *only* to defeat similarity/copyright matching.
#: They are refused anywhere in the pipeline, even if the caller supplies them
#: through a raw filter-string escape hatch.
EVASION_OPERATIONS: dict[str, str] = {
    "atempo": "tempo change - can be used to defeat audio matching",
    "rubberband": "pitch-preserving time stretch - can be used to defeat audio matching",
    "asetrate": "sample-rate (pitch) change - can be used to defeat audio matching",
    "asamplerate": "resampling used to shift pitch/spectrum",
    "channelmap-invert": "phase inversion - classic matching-evasion trick",
    "afftfilt-phaseinv": "spectral phase inversion - matching evasion",
    "mirror-video": "horizontal flip - can be used to defeat visual matching",
    "hflip": "horizontal flip - can be used to defeat visual matching",
    "vflip": "vertical flip - can be used to defeat visual matching",
    "crop-evade": "cropping specifically to remove others' attribution",
    "overlay-obscure-credit": "covering an existing credit with a new overlay",
    "adverse-noise": "adding noise to break audio fingerprints",
}

#: Filters that can only be produced by the *authorised* watermark-removal path
#: (see :func:`authorise_watermark_removal`).  They are refused in any
#: user-supplied filter graph, so the raw escape hatch cannot be used to smuggle
#: them in; only the module that carries the ownership attestation may emit them.
AUTHORISED_ONLY_FILTERS: tuple[str, ...] = (
    "delogo",
    "removelogo",
)

#: Raw ffmpeg filter names that must never appear in a generated filter graph.
EVASION_FILTER_TOKENS: tuple[str, ...] = (
    "deband",
    "atempo",
    "asetrate",
    "aresample-evade",
    "rubberband",
    "afftfilt",
    "phaseinvert",
    "hflip",
    "vflip",
    "reverse",
    "volumedetect-evade",
)

_SAFE_NAME_RE = re.compile(r"^[@A-Za-z0-9\u0900-\u097F][A-Za-z0-9 ._,!?'#&+\-\u0900-\u097F]{0,63}$")

CREDIT_STRIP_PATTERNS: tuple[str, ...] = (
    "strip credit",
    "strip attribution",
    "hide original owner",
    "hide the original",
    "replace credit",
    "remove credit",
    "remove attribution",
    "content id",
    "bypass copyright",
    "bypass content",
    "bypass claim",
    "avoid claim",
    "avoid strike",
    "no claim",
    "unclaimable",
    "not catch",
    "dodge copyright",
    "dodge claim",
    "evade copyright",
    "evade detection",
    "evade claim",
    "defeat matching",
    "fool the algorithm",
    "uncopyright",
)

#: (verb, object) combinations: catches "remove their credit", "hide the owner", ...
#: "watermark" is deliberately *not* in the object list: removing an overlay
#: mark from media you own is a legitimate capability (see
#: :func:`authorise_watermark_removal`).  The protection against misuse is
#: structural - only explicitly named regions can be touched, the operation
#: requires an ownership attestation, and the tool records what it removed.
EVASION_COMBOS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("remove", "strip", "delete", "hide", "cover", "obscure", "erase", "replace"),
     ("credit", "attribution", "copyright", "ownership", "channel name", "owner tag")),
    (("pitch", "tempo", "speed up", "slow down", "reverse", "mirror", "flip", "noise", "shake"),
     ("detection", "content id", "matching", "claim")),
)

#: References to *somebody else's* mark.  Removing an overlay from your own
#: footage is legitimate; removing the original creator's mark from their
#: video is attribution stripping, and the intent check refuses it.
#:
#: These are matched only in combination with a removal verb, so "remove my
#: watermark" is allowed while "remove their watermark" is not.
THIRD_PARTY_MARK_PATTERNS: tuple[str, ...] = (
    "their watermark",
    "their logo",
    "their stamp",
    "another creator's watermark",
    "another creator's logo",
    "someone else's watermark",
    "somebody else's watermark",
    "someone else's logo",
    "the original creator's watermark",
    "the original creator's logo",
    "the original owner's watermark",
    "the original uploader's watermark",
    "the creator's watermark",
    "the creator's logo",
    "the uploader's watermark",
    "the uploader's logo",
    "the owner's watermark",
    "the owner's logo",
    "the author's watermark",
    "original creator watermark",
    "creator's watermark",
    "creator's logo",
    "uploader's watermark",
    "uploader's logo",
    "owner's watermark",
    "owner's logo",
    "author's watermark",
)

#: Phrases that make the reference explicitly *the operator's own* mark.
#: These clear the third-party check.
OWN_MARK_PATTERNS: tuple[str, ...] = (
    "my watermark",
    "my own watermark",
    "my logo",
    "my own logo",
    "my stamp",
    "our watermark",
    "our logo",
    "i added",
    "i put",
    "i applied",
    "we added",
    "we put",
    "my preview watermark",
    "my test pattern",
)


@dataclass(frozen=True)
class PolicyDecision:
    """Result of :func:`review_request` - kept structured for tests/reports."""

    allowed: bool
    reasons: tuple[str, ...] = ()


def require_attestation(attested: bool, *, what: str) -> None:
    """Raise unless the operator attested they may edit this media."""
    if not attested:
        raise OwnershipNotAttested(
            f"refusing to {what} without an ownership/authorisation attestation. "
            + ATTESTATION_HELP
        )


def assert_local_input(path: str | object) -> None:
    """Refuse remote/URL inputs: no scraping, no DRM bypass, no stream extraction."""
    text = str(path).strip()
    if re.match(r"^(https?|rtmp|rtsp|ftp|pipe|concat|crypto):", text, re.I):
        raise PolicyViolation(
            f"input {text!r} is not a local file. Kartik Studio does not download "
            "protected YouTube streams, scrape restricted endpoints, bypass DRM or "
            "access controls. Point it at a media file you lawfully hold locally, or "
            "use the platform's own offline/save feature and then process that file."
        )
    if "youtube.com" in text.lower() or "youtu.be" in text.lower():
        raise PolicyViolation(
            f"input {text!r} looks like a YouTube reference rather than a local file. "
            "No private YouTube endpoints are used by this project. Export/save works "
            "on local files you are entitled to handle."
        )


def assert_not_evasion(intent: str | None = None, operations: tuple[str, ...] | list[str] = ()) -> None:
    """Refuse any request whose stated purpose or operations are detection evasion."""
    reasons: list[str] = []
    if intent:
        lowered = intent.lower()
        for pattern in CREDIT_STRIP_PATTERNS:
            if pattern in lowered:
                reasons.append(f"requested intent {intent!r} matches prohibited pattern {pattern!r}")
        for verbs, objects in EVASION_COMBOS:
            hits_v = [v for v in verbs if v in lowered]
            hits_o = [o for o in objects if o in lowered]
            if hits_v and hits_o:
                reasons.append(
                    f"requested intent {intent!r} combines {hits_v[0]!r} with {hits_o[0]!r}, "
                    "which is attribution removal or detection evasion"
                )
                break
        else:
            # Somebody else's mark.  Removing your own overlay is fine;
            # removing the original creator's mark is not.
            third_party = [p for p in THIRD_PARTY_MARK_PATTERNS if p in lowered]
            own = [p for p in OWN_MARK_PATTERNS if p in lowered]
            if third_party and not own:
                reasons.append(
                    f"requested intent {intent!r} refers to {third_party[0]!r}; removing "
                    "another creator's mark is attribution removal, not editing your own media"
                )
    for op in operations or ():
        key = str(op).strip().lower()
        if key in EVASION_OPERATIONS:
            reasons.append(f"operation {op!r}: {EVASION_OPERATIONS[key]}")
    if reasons:
        raise PolicyViolation(
            "refused by safety policy - this project does not help evade copyright "
            "detection, DRM, or platform restrictions. " + " | ".join(reasons)
        )


def authorise_watermark_removal(*, attested: bool, purpose: str | None = None) -> None:
    """Authorise removing a visual overlay mark from media the operator owns.

    This is a *capability*, not an evasion: it is legitimate to clean an
    overlay mark off footage you shot, or a preview stamp off a clip you
    licensed.  The safeguards are structural rather than word-based, because
    the pixels of "my watermark" and "someone else's watermark" are identical:

    * the operator must attest ownership or authorisation;
    * only **explicitly named regions** can be removed - there is no
      "remove every credit in the video" mode;
    * the tool records what it removed (region, method, evidence) in a sidecar
      and in the export manifest;
    * the free-text intent check still refuses "strip attribution", "hide the
      original owner", "dodge a claim" and similar framings.
    """
    require_attestation(
        attested,
        what="remove a visual overlay mark (logo, stamp, preview watermark) from this media",
    )
    if purpose:
        assert_not_evasion(intent=purpose)


def assert_clean_filtergraph(graph: str, *, authorised_watermark_removal: bool = False) -> None:
    """Guard the raw escape hatch: no evasion-shaped filters in user graphs.

    ``delogo``/``removelogo`` are refused here unless the caller is the
    authorised watermark-removal path, so a user-supplied filter string can
    never smuggle them in.
    """
    lowered = (graph or "").lower()
    hits = [tok for tok in EVASION_FILTER_TOKENS if tok.replace("-", "") in lowered.replace("-", "")]
    if not authorised_watermark_removal:
        hits += [tok for tok in AUTHORISED_ONLY_FILTERS if tok in lowered]
    if hits:
        raise PolicyViolation(
            f"filter graph rejected because it contains {', '.join(sorted(set(hits)))}: "
            "Kartik Studio does not provide detection-evasion processing."
        )


def validate_attribution_text(text: str) -> str:
    """Validate the optional Kartik watermark label.

    The label is meant to brand the operator's *own* work, so it must look like
    a handle rather than an impersonation of the platform, and must not try to
    instruct the tool to delete someone else's credit.
    """
    candidate = (text or "").strip()
    if not candidate:
        raise PolicyViolation("watermark text must not be empty")
    if len(candidate) > 64:
        raise PolicyViolation("watermark text must be 64 characters or fewer")
    if not _SAFE_NAME_RE.match(candidate):
        raise PolicyViolation(
            "watermark text may only contain letters, digits, spaces and simple "
            "punctuation (Devanagari is allowed); no markup or filter syntax"
        )
    lowered = candidate.lower()
    if any(bad in lowered for bad in ("youtube official", "official youtube", "google llc")):
        raise PolicyViolation(
            "watermark text may not impersonate YouTube or Google; this project is "
            "unofficial and must stay identifiable as such"
        )
    assert_not_evasion(intent=lowered)
    return candidate


def review_request(
    *,
    attested: bool = False,
    intent: str | None = None,
    operations: tuple[str, ...] | list[str] = (),
    network: bool = False,
) -> PolicyDecision:
    """Aggregate check used by the CLI before doing anything destructive."""
    reasons: list[str] = []
    if not attested:
        reasons.append("no ownership/authorisation attestation")
    try:
        assert_not_evasion(intent=intent, operations=operations)
    except PolicyViolation as exc:
        reasons.append(str(exc))
    if network:
        reasons.append("network operation requested - disabled by default policy")
    return PolicyDecision(allowed=not reasons, reasons=tuple(reasons))


def assert_offline(allow_network: bool, *, what: str) -> None:
    """Any component that could talk to a service must be explicitly opt-in."""
    if allow_network:
        raise PolicyViolation(
            f"{what} would require network access. Kartik Studio runs local-only by "
            "default; no credentials, no uploads, and no calls to private YouTube "
            "APIs are implemented."
        )
