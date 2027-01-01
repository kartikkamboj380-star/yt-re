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
    "delogo": "removes third-party logos/watermarks - disrespects attribution",
    "overlay-obscure-credit": "covering an existing credit with a new overlay",
    "adverse-noise": "adding noise to break audio fingerprints",
    "watermark-remove": "removing or replacing another creator's attribution",
}

#: Raw ffmpeg filter names that must never appear in a generated filter graph.
EVASION_FILTER_TOKENS: tuple[str, ...] = (
    "delogo",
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
    "remove watermark",
    "strip credit",
    "strip attribution",
    "hide original owner",
    "replace credit",
    "remove credit",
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

#: (verb, object) combinations: catches "remove their watermark", "hide the credit", ...
EVASION_COMBOS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("remove", "strip", "delete", "hide", "cover", "obscure", "erase", "replace", "blur"),
     ("watermark", "credit", "attribution", "logo", "copyright", "ownership", "channel name", "owner tag")),
    (("pitch", "tempo", "speed up", "slow down", "reverse", "mirror", "flip", "noise", "shake"),
     ("detection", "content id", "matching", "claim")),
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
    for op in operations or ():
        key = str(op).strip().lower()
        if key in EVASION_OPERATIONS:
            reasons.append(f"operation {op!r}: {EVASION_OPERATIONS[key]}")
    if reasons:
        raise PolicyViolation(
            "refused by safety policy - this project does not help evade copyright "
            "detection, DRM, or platform restrictions. " + " | ".join(reasons)
        )


def assert_clean_filtergraph(graph: str) -> None:
    """Guard the raw escape hatch: no evasion-shaped filters in user graphs."""
    lowered = (graph or "").lower()
    hits = [tok for tok in EVASION_FILTER_TOKENS if tok.replace("-", "") in lowered.replace("-", "")]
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
