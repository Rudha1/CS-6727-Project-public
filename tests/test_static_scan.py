"""Static scan: what a readable IPA yields, and the pre-registered prediction."""

import plistlib
import zipfile

import pytest

from audit import static_scan
from audit.static_scan import label_type, scan_ipa


def manifest(*types):
    return plistlib.dumps({
        "NSPrivacyCollectedDataTypes": [
            {"NSPrivacyCollectedDataType": t, "NSPrivacyCollectedDataTypeLinked": False,
             "NSPrivacyCollectedDataTypeTracking": False,
             "NSPrivacyCollectedDataTypePurposes": ["NSPrivacyCollectedDataTypePurposeAppFunctionality"]}
            for t in types],
        "NSPrivacyTrackingDomains": [],
    })


def build_ipa(path, files):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Payload/Notes.app/Notes", b"not a mach-o")
        for name, data in files.items():
            z.writestr(f"Payload/Notes.app/{name}", data)
    return path


@pytest.mark.parametrize("key,label", [
    ("NSPrivacyCollectedDataTypePhotosorVideos", "Photos or Videos"),
    ("NSPrivacyCollectedDataTypeEmailsOrTextMessages", "Emails or Text Messages"),
    ("NSPrivacyCollectedDataTypeOtherUserContent", "Other User Content"),
    ("NSPrivacyCollectedDataTypeUserID", "User ID"),
    ("NSPrivacyCollectedDataTypeHands", ""),
    ("SomethingElse", ""),
])
def test_manifest_types_map_onto_the_label_vocabulary(key, label):
    assert label_type(key) == label


def test_framework_sdk_and_manifest(tmp_path):
    r = scan_ipa("APP-01", build_ipa(tmp_path / "a.ipa", {
        "Frameworks/FirebaseAI.framework/Info.plist": plistlib.dumps({"CFBundleIdentifier": "org.cocoapods.FirebaseAI"}),
        "Frameworks/FirebaseFunctions.framework/Info.plist": plistlib.dumps({}),
        "PrivacyInfo.xcprivacy": manifest("NSPrivacyCollectedDataTypeOtherUserContent"),
    }))
    assert r.readable and r.ai_sdks == ["FirebaseAI"]
    assert r.ai_sdk_providers == ["google_firebase_ai_logic"] and r.ai_sdks_verified
    assert r.relay_sdks == ["FirebaseFunctions"]
    assert r.manifest_label_types == ["Other User Content"]
    assert r.manifest_purposes == ["App Functionality"]
    assert r.prediction == "direct"


def test_swift_package_resource_bundle_is_matched(tmp_path):
    """Statically linked packages leave no .framework, only Package_Target.bundle."""
    r = scan_ipa("APP-02", build_ipa(tmp_path / "b.ipa", {
        "SwiftOpenAI_SwiftOpenAI.bundle/PrivacyInfo.xcprivacy": manifest(),
    }))
    assert r.ai_sdks == ["SwiftOpenAI"] and r.prediction == "direct"
    assert r.manifests[0]["source"] == "SwiftOpenAI_SwiftOpenAI.bundle/PrivacyInfo.xcprivacy"


def test_endpoint_literal_in_a_readable_resource(tmp_path):
    r = scan_ipa("APP-03", build_ipa(tmp_path / "c.ipa", {
        "config.json": b'{"base": "https://api.openai.com/v1/chat/completions"}',
    }))
    assert r.endpoint_hosts == ["api.openai.com"] and r.endpoint_providers == ["openai"]
    assert r.prediction == "direct"


def test_on_device_only_and_no_signal(tmp_path):
    a = scan_ipa("APP-04", build_ipa(tmp_path / "d.ipa", {"Frameworks/MLX.framework/Info.plist": plistlib.dumps({})}))
    assert a.prediction == "on_device_only"
    b = scan_ipa("APP-05", build_ipa(tmp_path / "e.ipa", {"Info.plist": plistlib.dumps({})}))
    assert b.prediction == "no_direct_signal"


def test_missing_or_unreadable_ipa_is_unavailable(tmp_path):
    assert scan_ipa("APP-06", tmp_path / "none.ipa").prediction == "unavailable"
    bad = tmp_path / "bad.ipa"
    bad.write_bytes(b"not a zip")
    assert scan_ipa("APP-07", bad).prediction == "unavailable"


def test_committed_csv_carries_no_resource_or_framework_names(tmp_path, monkeypatch):
    from audit import paths
    from audit.util import read_csv
    monkeypatch.setattr(paths, "STATIC_SCAN_CSV", tmp_path / "data" / "static" / "static_scan.csv")
    monkeypatch.setattr(paths, "PRIVATE", tmp_path / "private")
    monkeypatch.setattr(static_scan, "IPA_DIR", tmp_path / "ipa")
    (tmp_path / "ipa").mkdir()
    build_ipa(tmp_path / "ipa" / "APP-01.ipa", {
        "Frameworks/NotesHelperKit.framework/Info.plist": plistlib.dumps({}),
        "NotesHelperSecrets.json": b'{"u": "https://api.anthropic.com"}',
    })
    assert static_scan.run(["APP-01"]) == 0
    text = (tmp_path / "data" / "static" / "static_scan.csv").read_text()
    assert "NotesHelper" not in text
    row = read_csv(tmp_path / "data" / "static" / "static_scan.csv")[0]
    assert row["endpoint_hosts_found"] == "api.anthropic.com" and row["static_prediction"] == "direct"


def test_download_script_uses_real_bundle_ids_and_never_logs_in(tmp_path, monkeypatch):
    from audit import paths
    from audit.util import write_csv
    monkeypatch.setattr(paths, "SAMPLE_CSV", tmp_path / "sample.csv")
    monkeypatch.setattr(paths, "ID_MAP", tmp_path / "id_map.csv")
    monkeypatch.setattr(static_scan, "IPA_DIR", tmp_path / "ipa")
    write_csv(paths.SAMPLE_CSV, [{"app_id": "APP-01", "frame_id": "FRAME-009"}], ("app_id", "frame_id"))
    write_csv(paths.ID_MAP, [{"frame_id": "FRAME-009", "bundleId": "com.example.notes"}],
              ("frame_id", "bundleId"))
    text = static_scan.write_download_script(["APP-01"]).read_text()
    assert "--bundle-identifier com.example.notes --purchase --output APP-01.ipa" in text
    assert "auth login" not in text.split("\n", 2)[2], "logging in stays with the user"


def macho(cryptid=None, fat=False):
    import struct
    cmds = b""
    n = 0
    if cryptid is not None:
        cmds += struct.pack("<IIIIII", 0x2C, 24, 16384, 4096, cryptid, 0)
        n += 1
    cmds += struct.pack("<II", 0x19, 8)
    n += 1
    thin = struct.pack("<IiiIIIII", 0xFEEDFACF, 0x0100000C, 0, 2, n, len(cmds), 0, 0) + cmds
    if not fat:
        return thin
    off = 4096
    head = struct.pack(">II", 0xCAFEBABE, 1) + struct.pack(">IIIII", 0x0100000C, 0, off, len(thin), 14)
    return head.ljust(off, b"\0") + thin


@pytest.mark.parametrize("data,want", [
    (macho(1), (True, 1)), (macho(0), (False, 0)), (macho(None), (False, 0)),
    (macho(1, fat=True), (True, 1)), (b"not a mach-o", (None, None)), (b"", (None, None)),
])
def test_encryption_read_from_the_load_commands(data, want):
    assert static_scan.check_encryption(data) == want


def test_ai_trace_is_separate_from_the_registered_prediction(tmp_path):
    r = scan_ipa("APP-08", build_ipa(tmp_path / "t.ipa", {
        "Base.lproj/Localizable.strings": b'"model" = "Powered by GPT-4o";',
        "AIProxy_AIProxy.bundle/Info.plist": plistlib.dumps({}),
    }))
    assert r.prediction == "no_direct_signal", "a trace never changes the registered prediction"
    assert r.ai_trace and r.trace_terms == ["AIProxy", "gpt-4o"]


def test_no_trace_without_a_provider_name(tmp_path):
    r = scan_ipa("APP-09", build_ipa(tmp_path / "u.ipa", {
        "Base.lproj/Localizable.strings": b'"t" = "Gemini horoscope for netflix.ai fans";',
    }))
    assert not r.ai_trace
