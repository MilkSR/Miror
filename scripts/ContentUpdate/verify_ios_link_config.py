#!/usr/bin/env python3
"""Validate both Miror Link transports and Nearby's single Bonjour TCP type."""

from __future__ import annotations

import hashlib
import plistlib
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
INFO_PLIST = REPO / "iosApp" / "iosApp" / "Info.plist"
ANDROID_TRANSPORT = (
    REPO
    / "composeApp/src/androidMain/kotlin/com/selenite/scanner/link/MirorLinkTransport.android.kt"
)
XCODE_PROJECT = REPO / "iosApp" / "iosApp.xcodeproj" / "project.pbxproj"

IOS_TRANSPORT = REPO / "composeApp/src/iosMain/kotlin/com/selenite/scanner/link/MirorLinkTransport.ios.kt"
# Nearby connections/implementation/mediums/utils.cc GenerateServiceType uses
# NsdServiceInfo::kTypeFromServiceIdHashLength = 6. Google's plist generator
# takes 12 uppercase hex characters and omits the terminal DNS root dot.
EXPECTED_BONJOUR_TYPE = "_83070E7F117D._tcp"

failures: list[str] = []


def fail(message: str) -> None:
    failures.append(message)
    print(f"  BAD  {message}")


def ok(message: str) -> None:
    print(f"  OK   {message}")


def shared_service_id(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    match = re.search(r'const val SERVICE_ID = "([^"]+)"', text)
    if not match:
        raise SystemExit(f"could not read SERVICE_ID from {path}")
    return match.group(1)


def main() -> int:
    failures.clear()
    service_id = shared_service_id(ANDROID_TRANSPORT)
    if service_id != shared_service_id(IOS_TRANSPORT):
        fail("Android and iOS SERVICE_ID values differ")
    digest = hashlib.sha256(service_id.encode("utf-8")).hexdigest().upper()
    if EXPECTED_BONJOUR_TYPE != f"_{digest[:12]}._tcp":
        fail("Pinned Bonjour type does not match the shared service ID")
    else:
        ok(f"{service_id} derives {EXPECTED_BONJOUR_TYPE}")
    plist = plistlib.loads(INFO_PLIST.read_bytes())
    for key in ("NSBluetoothAlwaysUsageDescription", "NSLocalNetworkUsageDescription"):
        if not plist.get(key):
            fail(f"{key} is missing")
    if plist.get("NSBonjourServices") != [EXPECTED_BONJOUR_TYPE]:
        fail(f"NSBonjourServices must contain only {EXPECTED_BONJOUR_TYPE}")
    else:
        ok("Single Bonjour service matches")
    project = XCODE_PROJECT.read_text(encoding="utf-8")
    if not re.search(r'productName = "?NearbyConnections"?;', project):
        fail("NearbyConnections SwiftPM product is missing")
    else:
        ok("NearbyConnections SwiftPM product present")
    if failures:
        return 1
    print("iOS Link configuration consistent.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
