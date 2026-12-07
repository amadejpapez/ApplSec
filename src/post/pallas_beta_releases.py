"""
Detect new beta and RC releases from Pallas beta channels.
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass

import helpers.pallas as pallas
import helpers.run_errors as run_errors
from helpers.posted_file import PostedFile
from helpers.session import session
from post.pallas_stable_releases import StableRelease
from release import Release

# Updates are split into types or catalogs. macOS is the only special one with its own catalog.
_ASSET_TYPE = "com.apple.MobileAsset.SoftwareUpdate"
_ASSET_TYPE_MAC = "com.apple.MobileAsset.MacSoftwareUpdate"


@dataclass(frozen=True)
class DeviceTarget:
    name: str
    product_type: str
    hw_model: str
    # Version the device reports to be on. Apple only offers newer releases, and betas of an older major
    # only to a device on it, so report the oldest major. Newer majors are still offered from their channels.
    product_version: str
    build_version: str
    beta_audiences: list[str]
    asset_type: str = _ASSET_TYPE


# Devices we request betas for, we only get betas for these devices
# For beta releases Apple ships releases of an older major only to devices dropped from the newest one, like iPadOS 26.7.4
# which is only offered to iPads that cannot run 27, so those OSes have a second target with such a device
_DEVICE_TARGETS: list[DeviceTarget] = [
    # iOS - active beta OS series are 18, 26 and 27
    DeviceTarget(
        name="iOS",
        product_type="iPhone18,1",  # iPhone 17 Pro (2025)
        hw_model="V53AP",
        product_version="26.0",
        build_version="23A341",
        beta_audiences=[
            "a5f921db-50af-448c-8f7e-3f093ca2c954",  # 27
            "da1941f6-9822-4347-b771-fb09c3509052",  # 26, as 27 did not drop any iPhones
        ],
    ),
    DeviceTarget(
        name="iOS",
        product_type="iPhone11,2",  # iPhone XS (2018), dropped from 26
        hw_model="D321AP",
        product_version="18.0",
        build_version="22A3354",
        beta_audiences=[
            "9953ae7e-ec38-48d6-9d3c-5c1a15a536dc",  # 18.x
        ],
    ),
    # iPadOS - active beta OS series are 18, 26 and 27
    DeviceTarget(
        name="iPadOS",
        product_type="iPad16,3",  # iPad Pro 11" M4 (2024)
        hw_model="J717AP",
        product_version="18.0",
        build_version="22A3354",
        beta_audiences=[
            "a5f921db-50af-448c-8f7e-3f093ca2c954",  # 27
            "da1941f6-9822-4347-b771-fb09c3509052",  # 26
        ],
    ),
    DeviceTarget(
        name="iPadOS",
        product_type="iPad8,1",  # iPad Pro 11" (2018), dropped from 27
        hw_model="J317AP",
        product_version="18.0",
        build_version="22A3354",
        beta_audiences=[
            "da1941f6-9822-4347-b771-fb09c3509052",  # 26
        ],
    ),
    DeviceTarget(
        name="iPadOS",
        product_type="iPad7,11",  # iPad 7th generation (2019), dropped from 26
        hw_model="J171AP",
        product_version="18.0",
        build_version="22A3354",
        beta_audiences=[
            "9953ae7e-ec38-48d6-9d3c-5c1a15a536dc",  # 18.x
        ],
    ),
    # macOS - active beta OS series are 15, 26 and 27
    DeviceTarget(
        name="macOS",
        product_type="Mac15,3",  # MacBook Pro 14" M3 (2023)
        hw_model="J504AP",
        product_version="15.0",
        build_version="24A335",
        asset_type=_ASSET_TYPE_MAC,
        beta_audiences=[
            "621ba5ab-54b6-4a71-891a-425ac0ce4551",  # 27
            "832afda4-7283-41da-a95b-75f4a151e473",  # 26
            "98df7800-8378-4469-93bf-5912da21a1e1",  # 15
        ],
    ),
    # tvOS - active beta OS series are 26 and 27
    DeviceTarget(
        name="tvOS",
        product_type="AppleTV14,1",  # Apple TV 4K 3rd generation (2022)
        hw_model="J255AP",
        product_version="18.0",
        build_version="22J357",
        beta_audiences=[
            "6ca2978e-e976-48b5-9b85-cba646d5dea8",  # 27
        ],
    ),
    DeviceTarget(
        name="tvOS",
        product_type="AppleTV6,2",  # Apple TV 4K 1st generation (2017), dropped from 27
        hw_model="J105aAP",
        product_version="18.0",
        build_version="22J357",
        beta_audiences=[
            "69cc7bd5-9ff2-4f5e-8b4f-30955542a81d",  # 26
        ],
    ),
    # watchOS - active beta OS series are 26 and 27
    DeviceTarget(
        name="watchOS",
        product_type="Watch7,17",  # Apple Watch Series 11 (2025)
        hw_model="N227sAP",
        product_version="26.0",
        build_version="23R354",
        beta_audiences=[
            "973a069a-8d0c-4247-8239-9493f14ee56e",  # 27
        ],
    ),
    DeviceTarget(
        name="watchOS",
        product_type="Watch6,14",  # Apple Watch Series 8 (2022), dropped from 27
        hw_model="N197sAP",
        product_version="11.0",
        build_version="22R349",
        beta_audiences=[
            "e73d2741-8003-45cd-b909-86b9840f2ea2",  # 26
        ],
    ),
    # visionOS - active beta OS series is 27
    DeviceTarget(
        name="visionOS",
        product_type="RealityDevice17,1",  # Apple Vision Pro M5 (2025)
        hw_model="N301aAP",
        product_version="26.6.1",
        build_version="23O780",
        beta_audiences=[
            "3796f01d-bf07-45c2-8df6-ad7300055ed9",  # 27
        ],
    ),
    # HomePod Software (audioOS) - active beta OS series is 27
    DeviceTarget(
        name="HomePod Software",
        product_type="AudioAccessory11,1",  # HomePod mini 2 (2026)
        hw_model="B525AP",
        product_version="27.0",
        build_version="24J361",
        beta_audiences=[
            "377d5d3a-03bc-41ae-b1d9-96694d79d5c3",  # 27
        ],
    ),
]


def _decode_response(jws: str) -> dict:
    """Asset response is a signed JWS in the format of "header.payload.signature"."""
    payload = jws.split(".")[1]
    payload += "=" * (-len(payload) % 4)

    return json.loads(base64.urlsafe_b64decode(payload))


def _get_offered_beta_updates_for_device(device_target: DeviceTarget, audience: str) -> list[dict]:
    """Return what the target device is offered on the given channel."""
    response = session.post(
        url=pallas.URL + "/assets",
        json={
            "ClientVersion": 2,
            "AssetType": device_target.asset_type,
            "AssetAudience": audience,
            "ProductType": device_target.product_type,
            "HWModelStr": device_target.hw_model,
            "ProductVersion": device_target.product_version,
            "BuildVersion": device_target.build_version,
            "CompatibilityVersion": 20,
        },
        verify=pallas.APPLE_ROOT_CA,
        timeout=30,
    )
    response.raise_for_status()

    return _decode_response(response.text)["Assets"]


def get_beta_updates() -> list[tuple[str, dict]]:
    """Return all assets from beta channels for target devices as (OS name, asset)."""
    beta_assets = []

    for target in _DEVICE_TARGETS:
        for audience in target.beta_audiences:
            try:
                beta_assets += [(target.name, asset) for asset in _get_offered_beta_updates_for_device(target, audience)]
            except Exception as e:
                print(f"ERROR: Pallas request failed for {target.name} ({audience})\n" + repr(e) + "\n")
                run_errors.errors.append(e)

    return beta_assets


def _get_beta_key(record: dict) -> tuple:
    """Return beta or RC of the same version for sorting: betas before RCs, then by build."""
    # Split into parts for comparison: "24C5037i" -> ((24, ""), (-1, "C"), (5037, ""), (-1, "i")).
    build_key = tuple((int(part), "") if part.isdigit() else (-1, part) for part in re.findall(r"\d+|\D+", record["build"]))

    return record["type"] == "RC", build_key


def _parse_beta_number(asset: dict) -> int | None:
    """Return the beta number from a documentation ID: "iOS273Beta1" -> 1."""
    beta_number = re.search(r"Beta(\d+)$", asset.get("SUDocumentationID", ""))

    return int(beta_number.group(1)) if beta_number else None


def _is_older_than_stable(latest_versions: dict[str, dict[str, str]], os_name: str, version: str) -> bool:
    """
    Return True if a version is not newer than the latest stable of its major.
    Apple keep serving old betas and stable releases long after, which are not in stable releases from PMV anymore.
    """
    latest = latest_versions.get(os_name)
    if not latest:
        return False

    major = version.split(".")[0]
    if major in latest:
        return pallas.split_version_into_key(version) <= pallas.split_version_into_key(latest[major])

    # A major older than the newest released one that is not released anymore, like tvOS 18 when only 26 and 27 are
    return int(major) < max(int(latest_major) for latest_major in latest)


def get_new(beta_assets: list[tuple[str, dict]], stable_releases: list[StableRelease], latest_stable_versions: dict[str, dict[str, str]]) -> list[Release]:
    """Return new beta and RC releases that have not been posted yet."""
    stable_build_numbers = {release.build for release in stable_releases}
    latest_returned: dict[tuple[str, str], dict] = {}

    for os_name, asset in beta_assets:
        try:
            # "9.9.27.3" -> "27.3" and "27.0" -> "27"
            version = asset["OSVersion"].removeprefix("9.9.").removesuffix(".0")
            build = asset["Build"]
            older_than_stable = _is_older_than_stable(latest_stable_versions, os_name, version)
        except (KeyError, AttributeError, ValueError) as e:
            print(f"ERROR: Pallas asset for {os_name} is missing its version or build, skipping it\n" + repr(e) + "\n")
            run_errors.errors.append(e)
            continue

        if older_than_stable:
            continue

        # If not marked as public seed -> is beta
        if asset.get("RestoreVersionInfo", {}).get("IsSeed", False):
            # tvOS has no beta number in its documentation ID, just "PreRelease", so leave it as just "beta"
            release_type, beta_number = "beta", _parse_beta_number(asset)
        elif not stable_build_numbers or build in stable_build_numbers:
            # Beta channels also contain stable releases and RCs do not have the beta flag, so anything not in stable release from PVM is considered an RC.
            # If build is in stable builds skip it. Also skip if there are no stable builds to compare with.
            continue
        else:
            # Not in stable builds and not marked as a beta, assume it is RC
            release_type, beta_number = "RC", None

        record: dict = {"type": release_type}
        if beta_number is not None:
            record["beta"] = beta_number
        record["build"] = build

        returned = latest_returned.get((os_name, version))
        if not returned or _get_beta_key(record) > _get_beta_key(returned):
            latest_returned[(os_name, version)] = record

    beta_releases: list[Release] = []

    for (os_name, version), record in latest_returned.items():
        posted = PostedFile.data["posts"]["beta_releases"].setdefault(os_name, {})
        latest = posted.get(version)
        if latest and _get_beta_key(latest) >= _get_beta_key(record):
            continue

        posted[version] = record

        label = record["type"] if "beta" not in record else f"{record['type']} {record['beta']}"
        beta_releases.append(Release.from_pallas(os_name, version, f"{label} ({record['build']})"))

    return beta_releases


def format_releases(releases: list[Release]) -> list[str]:
    """
    🧪 NEW BETA RELEASES 🧪

    📱 iOS 16.6 beta 2 (20G5037d)
    📱 iPadOS 16.6 beta 2 (20G5037d)
    💻 macOS 13.5 beta 2 (22G5038d)
    """
    if not releases:
        return []

    post_text = []

    pallas.sort_releases(releases)

    for release in releases:
        post_text.append(f"{release.emoji} {release.name}\n")

    plural = "S" if len(releases) > 1 else ""
    post_text.insert(0, f"🧪 NEW BETA RELEASE{plural} 🧪\n\n")

    return post_text
