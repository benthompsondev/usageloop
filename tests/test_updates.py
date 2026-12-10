from io import BytesIO
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest

from unittest import mock

from sentinel.updates import (
    ArtifactUnavailableError,
    GitHubReleaseUpdater,
    HostArtifact,
    UpdateCheckResult,
    UpdateError,
    VerifiedInstaller,
    is_newer_version,
    parse_release,
    summarize_release_notes,
)
from sentinel.product import PRODUCT


class FakeResponse(BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()


def asset(name: str, version: str = "0.5.0"):
    return {
        "name": name,
        "browser_download_url": (
            "https://github.com/benthompsondev/usageloop/"
            f"releases/download/v{version}/{name}"
        ),
    }


def release_payload(
    *,
    version: str = "0.5.0",
    include_checksum: bool = True,
    platforms: tuple[str, ...] = ("windows",),
):
    """A release carrying whichever platforms' assets a case needs."""
    assets = []
    if "windows" in platforms:
        assets.append(asset(PRODUCT.installer_filename, version))
        if include_checksum:
            assets.append(asset(PRODUCT.checksum_filename, version))
    if "linux" in platforms:
        assets.append(asset(PRODUCT.linux_archive_name(version), version))
        if include_checksum:
            assets.append(asset(PRODUCT.linux_checksum_name(version), version))
    return {
        "tag_name": f"v{version}",
        "html_url": "https://github.com/benthompsondev/usageloop/releases/tag/v0.5.0",
        "body": "## Changes\n- Cleaner dashboard\n- Safer updater\n\nLonger detail.",
        "draft": False,
        "prerelease": False,
        "assets": assets,
    }


class UpdateParsingTests(unittest.TestCase):
    def test_version_comparison_never_treats_equal_or_older_as_update(self) -> None:
        self.assertTrue(is_newer_version("0.5.0", "0.4.0"))
        self.assertFalse(is_newer_version("0.4.0", "0.4.0"))
        self.assertFalse(is_newer_version("0.3.9", "0.4.0"))
        with self.assertRaises(UpdateError):
            is_newer_version("latest", "0.4.0")

    def test_installed_091_accepts_100_as_a_normal_update(self) -> None:
        self.assertTrue(is_newer_version("1.0.0", "0.9.1"))

    def test_release_requires_exact_installer_and_checksum_assets(self) -> None:
        release = parse_release(
            release_payload(), installed_version="0.4.0", windows=True
        )
        self.assertIsNotNone(release)
        self.assertEqual("0.5.0", release.version)
        self.assertEqual(PRODUCT.installer_filename, release.payload.name)
        self.assertEqual(PRODUCT.checksum_filename, release.checksum.name)

        with self.assertRaises(UpdateError):
            parse_release(
                release_payload(include_checksum=False),
                installed_version="0.4.0",
                windows=True,
            )

    def test_linux_selects_the_versioned_archive_not_the_windows_installer(self) -> None:
        release = parse_release(
            release_payload(platforms=("windows", "linux")),
            installed_version="0.4.0",
            windows=False,
        )
        self.assertEqual(PRODUCT.linux_archive_name("0.5.0"), release.payload.name)
        self.assertEqual(PRODUCT.linux_checksum_name("0.5.0"), release.checksum.name)
        # The Windows installer must not appear anywhere Linux could reach it.
        self.assertNotIn(".exe", release.payload.download_url)
        self.assertNotIn(".exe", release.checksum.download_url)

    def test_a_windows_only_release_reads_as_nothing_for_linux_yet(self) -> None:
        # Every release published so far is Windows-only, so this is the state
        # a Linux user is in today. It must not look like a failure.
        with self.assertRaises(ArtifactUnavailableError) as caught:
            parse_release(
                release_payload(platforms=("windows",)),
                installed_version="0.4.0",
                windows=False,
            )
        self.assertEqual("0.5.0", caught.exception.version)
        self.assertIn("Linux archive", str(caught.exception))

    def test_a_linux_only_release_reads_as_nothing_for_windows_yet(self) -> None:
        with self.assertRaises(ArtifactUnavailableError) as caught:
            parse_release(
                release_payload(platforms=("linux",)),
                installed_version="0.4.0",
                windows=True,
            )
        self.assertIn("Windows installer", str(caught.exception))

    def test_half_a_pair_is_a_broken_release_not_a_missing_platform(self) -> None:
        payload = release_payload(platforms=("linux",), include_checksum=False)
        with self.assertRaises(UpdateError) as caught:
            parse_release(payload, installed_version="0.4.0", windows=False)
        self.assertNotIsInstance(caught.exception, ArtifactUnavailableError)

    def test_check_reports_a_missing_platform_download_without_erroring(self) -> None:
        def opener(_request, _timeout):
            return FakeResponse(
                json.dumps(release_payload(platforms=("windows",))).encode("utf-8")
            )

        updater = GitHubReleaseUpdater(
            product=replace(PRODUCT, github_owner="fixture-owner", version="0.4.0"), opener=opener
        )
        with mock.patch("sentinel.updates.is_windows", return_value=False):
            result = updater.check()

        self.assertEqual("no_artifact", result.status)
        self.assertEqual("0.5.0", result.unavailable.version)
        self.assertIsNone(result.release)

    def test_each_host_names_its_own_artifact(self) -> None:
        self.assertEqual(
            (PRODUCT.installer_filename, PRODUCT.checksum_filename),
            (
                HostArtifact.for_host("1.2.3", windows=True).payload_name,
                HostArtifact.for_host("1.2.3", windows=True).checksum_name,
            ),
        )
        linux = HostArtifact.for_host("1.2.3", windows=False)
        self.assertEqual("UsageLoopDual-1.2.3-linux-x86_64.tar.gz", linux.payload_name)
        self.assertEqual(f"{linux.payload_name}.sha256", linux.checksum_name)

    def test_release_notes_are_plain_concise_lines(self) -> None:
        self.assertEqual(
            ("Cleaner dashboard", "Safer updater", "Longer detail."),
            summarize_release_notes(release_payload()["body"]),
        )

    def test_explicit_summary_uses_complete_items_and_stops_at_the_next_section(self) -> None:
        body = (
            "# UsageLoop\n\nThe introduction wraps here\nacross two source lines.\n\n"
            "## Update summary\n\n![hero](hero.png)\n"
            "- **The dashboard** shows the remaining allowance\n  with a live countdown.\n"
            "2. See [reset details](https://example.org/guide_(notes)) and `recent_starts`.\n"
            "~~~md\n- Example Markdown is ignored.\n~~~\n"
            "## Installation\n- Quit from the tray.\n"
        )
        self.assertEqual(
            ("The dashboard shows the remaining allowance with a live countdown.",
             "See reset details and recent_starts."),
            summarize_release_notes(body),
        )

    def test_legacy_notes_prefer_real_changes_to_wrapped_intro(self) -> None:
        body = (
            "# Version\n\nI started this project\nto check usage.\n\n"
            "![Screenshot](demo.png)\n\n## What changed\n"
            "* Fixed the update pane for\n  small windows.\n"
            "* See [settings][help] and *reset details*.\n\n[help]: https://example.org\n"
        )
        self.assertEqual(
            ("Fixed the update pane for small windows.", "See settings and reset details."),
            summarize_release_notes(body, limit=2),
        )

    def test_paragraph_only_notes_join_wrapped_lines(self) -> None:
        self.assertEqual(
            ("This release fixes scheduled starts after a restart.",),
            summarize_release_notes("## Overview\n\nThis release fixes scheduled\nstarts after a restart."),
        )


class GitHubReleaseUpdaterTests(unittest.TestCase):
    def test_unpublished_product_does_not_request_an_upstream_release(self) -> None:
        opener = mock.Mock(side_effect=AssertionError("An unpublished build must not use the network"))
        result = GitHubReleaseUpdater(opener=opener).check()
        self.assertEqual(UpdateCheckResult("no_channel"), result)
        opener.assert_not_called()

    def test_check_uses_one_public_github_request_and_returns_update(self) -> None:
        calls = []

        def opener(request, timeout):
            calls.append((request.full_url, timeout, dict(request.header_items())))
            return FakeResponse(json.dumps(release_payload()).encode("utf-8"))

        updater = GitHubReleaseUpdater(product=replace(PRODUCT, github_owner="fixture-owner", version="0.4.0"), opener=opener)
        with mock.patch("sentinel.updates.is_windows", return_value=True):
            result = updater.check()

        self.assertEqual("update_available", result.status)
        self.assertEqual("0.5.0", result.release.version)
        self.assertEqual(1, len(calls))
        self.assertEqual("https://api.github.com/repos/fixture-owner/usageloop-dual/releases/latest", calls[0][0])

    def test_download_verifies_checksum_before_returning_installer(self) -> None:
        installer = b"safe installer bytes"
        checksum = (
            "15c7bd0073705a92a42091875c976f622ee8ac13602127b9bd72d2c9d74ff3ba"
            f"  {PRODUCT.installer_filename}\n"
        ).encode("ascii")
        responses = iter([checksum, installer])

        def opener(_request, timeout):
            return FakeResponse(next(responses))

        release = parse_release(
            release_payload(), installed_version="0.4.0", windows=True
        )
        with tempfile.TemporaryDirectory() as directory:
            result = GitHubReleaseUpdater(opener=opener).download(
                release, destination_root=Path(directory)
            )
            self.assertIsInstance(result, VerifiedInstaller)
            self.assertEqual(installer, result.path.read_bytes())

    def test_installer_is_reverified_immediately_before_launch(self) -> None:
        installer = b"safe installer bytes"
        checksum = (
            "15c7bd0073705a92a42091875c976f622ee8ac13602127b9bd72d2c9d74ff3ba"
            f"  {PRODUCT.installer_filename}\n"
        ).encode("ascii")
        responses = iter([checksum, installer])
        launches = []

        def opener(_request, timeout):
            return FakeResponse(next(responses))

        release = parse_release(
            release_payload(), installed_version="0.4.0", windows=True
        )
        with tempfile.TemporaryDirectory() as directory:
            updater = GitHubReleaseUpdater(
                opener=opener,
                process_launcher=lambda args, cwd: launches.append((args, cwd)),
            )
            verified = updater.download(release, destination_root=Path(directory))
            verified.path.write_bytes(b"replaced after verification")

            with mock.patch("sentinel.updates.is_windows", return_value=True):
                with self.assertRaisesRegex(UpdateError, "changed after download"):
                    updater.launch_installer(verified)
            self.assertEqual([], launches)

    def test_linux_never_runs_the_windows_installer(self) -> None:
        # The Linux flow cannot reach this call, and if anything ever routed
        # there it must refuse rather than exec a Windows binary.
        updater = GitHubReleaseUpdater(
            process_launcher=lambda args, cwd: self.fail("nothing may be launched")
        )
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / PRODUCT.installer_filename
            target.write_bytes(b"windows installer")
            verified = VerifiedInstaller(target, "0" * 64)
            with mock.patch("sentinel.updates.is_windows", return_value=False):
                with self.assertRaisesRegex(UpdateError, "cannot be run on this system"):
                    updater.launch_installer(verified)

    def test_checksum_mismatch_refuses_installer(self) -> None:
        responses = iter(
            [
                ("0" * 64 + f"  {PRODUCT.installer_filename}\n").encode("ascii"),
                b"tampered",
            ]
        )

        def opener(_request, timeout):
            return FakeResponse(next(responses))

        release = parse_release(
            release_payload(), installed_version="0.4.0", windows=True
        )
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(UpdateError, "checksum"):
                GitHubReleaseUpdater(opener=opener).download(
                    release, destination_root=Path(directory)
                )
            self.assertEqual([], list(Path(directory).rglob("*.exe")))

    def test_linux_download_verifies_the_archive_checksum(self) -> None:
        archive = b"linux archive bytes"
        name = PRODUCT.linux_archive_name("0.5.0")
        checksum = (
            "83d3d1e1a45c0a2c0d3f2a1b0f1d4d6b90a2ec3a0b4b4c5d6e7f8091a2b3c4d5"
            f"  {name}\n"
        ).encode("ascii")
        responses = iter([checksum, archive])

        def opener(_request, _timeout):
            return FakeResponse(next(responses))

        release = parse_release(
            release_payload(platforms=("linux",)),
            installed_version="0.4.0",
            windows=False,
        )
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(UpdateError, "checksum did not match"):
                GitHubReleaseUpdater(opener=opener).download(
                    release, destination_root=Path(directory)
                )
            self.assertEqual([], list(Path(directory).rglob("*.tar.gz")))




class ReleaseLookupFailureTests(unittest.TestCase):
    """GitHub answering is not the same as GitHub being unreachable."""

    def _updater(self, error):
        def opener(_request, _timeout):
            raise error

        return GitHubReleaseUpdater(product=replace(PRODUCT, github_owner="fixture-owner"), opener=opener)

    def test_repository_without_a_published_release_is_not_an_error(self) -> None:
        from urllib.error import HTTPError

        error = HTTPError("https://api.github.com", 404, "Not Found", {}, None)
        result = self._updater(error).check()
        self.assertEqual(UpdateCheckResult("no_release"), result)

    def test_current_release_is_distinct_from_repository_without_a_release(self) -> None:
        payload = release_payload(version=PRODUCT.version)

        def opener(_request, _timeout):
            return FakeResponse(json.dumps(payload).encode("utf-8"))

        result = GitHubReleaseUpdater(product=replace(PRODUCT, github_owner="fixture-owner"), opener=opener).check()
        self.assertEqual(UpdateCheckResult("latest"), result)

    def test_other_http_errors_say_github_replied(self) -> None:
        from urllib.error import HTTPError

        error = HTTPError("https://api.github.com", 503, "Unavailable", {}, None)
        with self.assertRaises(UpdateError) as caught:
            self._updater(error).check()
        self.assertIn("503", str(caught.exception))
        self.assertNotIn("connection", str(caught.exception).lower())

    def test_real_connectivity_failure_still_mentions_the_connection(self) -> None:
        with self.assertRaises(UpdateError) as caught:
            self._updater(OSError("no route to host")).check()
        self.assertIn("connection", str(caught.exception).lower())


if __name__ == "__main__":
    unittest.main()
