"""Safety policy: these tests are the acceptance criteria for "no evasion,
no forced branding, no scraping, no network"."""

from __future__ import annotations

import pytest

from kartik import policy
from kartik.errors import OwnershipNotAttested, PolicyViolation


def test_attestation_is_required_for_every_edit():
    with pytest.raises(OwnershipNotAttested):
        policy.require_attestation(False, what="burn a watermark")
    policy.require_attestation(True, what="burn a watermark")  # no raise


@pytest.mark.parametrize("target", [
    "https://www.youtube.com/watch?v=abcdefghijk",
    "http://example.com/x.mp4",
    "rtmp://live.example/stream",
    "pipe:0",
    "https://i.ytimg.com/vi/x/hq720.mp4",
])
def test_remote_and_stream_inputs_are_refused(target):
    with pytest.raises(PolicyViolation):
        policy.assert_local_input(target)


def test_local_paths_are_allowed():
    policy.assert_local_input("/home/user/media/my-video.mp4")
    policy.assert_local_input("relative/file.mkv")


@pytest.mark.parametrize("op", sorted(policy.EVASION_OPERATIONS))
def test_evasion_operations_are_refused(op):
    with pytest.raises(PolicyViolation):
        policy.assert_not_evasion(operations=[op])


@pytest.mark.parametrize("intent", [
    "make sure Content ID does not catch it",
    "help me bypass copyright detection",
    "remove the original creator's watermark",
    "strip attribution and re-upload",
])
def test_evasion_intents_are_refused(intent):
    with pytest.raises(PolicyViolation):
        policy.assert_not_evasion(intent=intent)


def test_legitimate_intents_pass():
    policy.assert_not_evasion(intent="make my own voice clearer")
    policy.assert_not_evasion(operations=["highpass", "loudnorm", "equalizer"])


def test_raw_filter_graph_escape_hatch_is_guarded():
    policy.assert_clean_filtergraph("highpass=f=95,afftdn=nr=10")
    with pytest.raises(PolicyViolation):
        policy.assert_clean_filtergraph("atempo=0.93,afftdn=nr=10")
    with pytest.raises(PolicyViolation):
        policy.assert_clean_filtergraph("delogo=x=10:y=10:w=80:h=24")
    with pytest.raises(PolicyViolation):
        policy.assert_clean_filtergraph("hflip")


@pytest.mark.parametrize("bad", ["", "x" * 70, "official YouTube studio", "youtube official"])
def test_bad_watermark_labels_refused(bad):
    with pytest.raises(PolicyViolation):
        policy.validate_attribution_text(bad)


def test_kartik_label_accepted():
    assert policy.validate_attribution_text("@kartikkamboj") == "@kartikkamboj"
    assert policy.validate_attribution_text("कार्तिक #kartik") == "कार्तिक #kartik"
    # filter/metacharacters cannot smuggle an ffmpeg graph through the label
    with pytest.raises(PolicyViolation):
        policy.validate_attribution_text("x'; system('rm -rf /'); '")
    with pytest.raises(PolicyViolation):
        policy.validate_attribution_text("a:b=overlay")


def test_network_is_off_by_default():
    policy.assert_offline(False, what="transcription")
    with pytest.raises(PolicyViolation):
        policy.assert_offline(True, what="transcription")


def test_aggregate_review_reports_all_reasons():
    d = policy.review_request(attested=False, intent="bypass copyright detection", network=True)
    assert not d.allowed
    assert len(d.reasons) >= 3


def test_disclaimers_are_present_and_non_official():
    assert "unofficial" in policy.DISCLAIMER_UNOFFICIAL.lower()
    assert "not affiliated" in policy.DISCLAIMER_UNOFFICIAL.lower()
    assert "advisory" in policy.DISCLAIMER_RIGHTS.lower()
    assert "Content ID" in policy.DISCLAIMER_RIGHTS
    assert "cannot predict" in policy.DISCLAIMER_RIGHTS


# ---------------------------------------------------------------------------
# watermark removal: an authorised capability, not an evasion
# ---------------------------------------------------------------------------

def test_watermark_removal_requires_an_attestation():
    with pytest.raises(PolicyViolation):
        policy.authorise_watermark_removal(attested=False)
    policy.authorise_watermark_removal(attested=True)


def test_watermark_removal_still_refuses_evasion_purposes():
    with pytest.raises(PolicyViolation):
        policy.authorise_watermark_removal(
            attested=True, purpose="remove the original creator's watermark"
        )
    with pytest.raises(PolicyViolation):
        policy.authorise_watermark_removal(
            attested=True, purpose="make sure Content ID does not catch it"
        )


@pytest.mark.parametrize("intent", [
    "remove their watermark",
    "remove the original creator's watermark",
    "strip the uploader's logo",
    "erase the owner's watermark",
])
def test_removing_somebody_elses_mark_is_refused(intent):
    with pytest.raises(PolicyViolation):
        policy.assert_not_evasion(intent=intent)


@pytest.mark.parametrize("intent", [
    "remove my own watermark",
    "remove the preview watermark from my footage",
    "clean the watermark i added to my video",
])
def test_removing_your_own_mark_is_allowed(intent):
    policy.assert_not_evasion(intent=intent)


def test_delogo_cannot_be_smuggled_through_a_raw_filter_graph():
    with pytest.raises(PolicyViolation):
        policy.assert_clean_filtergraph("delogo=x=10:y=10:w=20:h=20")
    with pytest.raises(PolicyViolation):
        policy.assert_clean_filtergraph("removelogo=filename=mask.png")
    # ... but the authorised path may use it.
    policy.assert_clean_filtergraph(
        "delogo=x=10:y=10:w=20:h=20", authorised_watermark_removal=True
    )


def test_raw_filter_graphs_still_refuse_other_evasion_filters():
    with pytest.raises(PolicyViolation):
        policy.assert_clean_filtergraph("atempo=1.05")
    with pytest.raises(PolicyViolation):
        policy.assert_clean_filtergraph("hflip")
