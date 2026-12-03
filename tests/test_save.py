from contextlib import chdir, redirect_stdout
from errno import ENOSPC, EXDEV
from io import StringIO
from pathlib import Path
from unittest.mock import patch
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "7z-edit.py"
SEVEN_ZIP = shutil.which("7z") or shutil.which("7zz")


@unittest.skipUnless(SEVEN_ZIP, "7-Zip is required")
class ArchiveSaveTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / "payload.txt").write_bytes(b"original")

    def make_archive(self, name):
        subprocess.run(
            [SEVEN_ZIP, "a", "-sae", name, "payload.txt"],
            cwd=self.root,
            check=True,
            capture_output=True,
        )
        return self.root / name

    def content(self, archive):
        return subprocess.check_output(
            [SEVEN_ZIP, "x", "-so", archive, "payload.txt"], cwd=self.root
        )

    def edit_archive(self, name, *commands, options=()):
        main = runpy.run_path(str(SCRIPT))["main"]
        user_input = iter(commands)
        output = StringIO()

        checkout = None

        def edit(folder):
            nonlocal checkout
            checkout = Path(folder)
            (checkout / "payload.txt").write_bytes(b"edited")

        def prompt(_):
            command = next(user_input)
            return command(checkout) if callable(command) else command

        with (
            chdir(self.root),
            redirect_stdout(output),
            patch.object(sys, "argv", [str(SCRIPT), *options, name]),
            patch.dict(main.__globals__, {
                "szedit_input": prompt,
                "szedit_getpass": lambda _: "",
                "try_open_explorer": edit,
            }),
        ):
            try:
                main()
            except SystemExit as error:
                return error.code, output.getvalue()
        return 0, output.getvalue()

    def test_can_retry_after_saving_to_a_missing_directory(self):
        archive = self.make_archive("archive.7z")

        status, output = self.edit_archive(
            archive.name, "mv", "missing/edited.7z", "wq", "mv", "edited.7z", "wq"
        )

        self.assertEqual(status, 0, output)
        self.assertIn("Save failed", output)
        self.assertEqual(self.content("edited.7z"), b"edited")
        self.assertFalse(archive.exists())

    def test_checkout_destination_keeps_edits_available_for_a_retry(self):
        archive = self.make_archive("archive.7z")
        original = archive.read_bytes()

        def persistent_destination(_):
            self.assertEqual(archive.read_bytes(), original)
            return "edited.7z"

        status, output = self.edit_archive(
            archive.name,
            "mv", lambda checkout: str(checkout / "discarded.7z"), "wq",
            "mv", persistent_destination, "wq",
        )

        self.assertEqual(status, 0, output)
        self.assertIn("Choose a destination outside the temporary folders", output)
        self.assertEqual(self.content("edited.7z"), b"edited")

    def test_directory_destination_requires_an_archive_filename(self):
        archive = self.make_archive("archive.7z")
        destination = self.root / "existing.7z"
        destination.mkdir()

        status, output = self.edit_archive(
            archive.name, "mv", destination.name, "wq", "mv", "edited.7z", "wq"
        )

        self.assertEqual(status, 0, output)
        self.assertIn("Choose a file path for the output archive", output)
        self.assertEqual(list(destination.iterdir()), [])
        self.assertEqual(self.content("edited.7z"), b"edited")

    def test_archive_changed_during_edit_is_preserved_on_retry(self):
        archive = self.make_archive("archive.7z")
        (self.root / "payload.txt").write_bytes(b"external edit")
        updated = self.make_archive("external.7z")

        def replace_original(_):
            updated.replace(archive)
            return "wq"

        status, output = self.edit_archive(
            archive.name, replace_original, "mv", "edited.7z", "wq"
        )

        self.assertEqual(status, 0, output)
        self.assertEqual(self.content(archive.name), b"external edit")
        self.assertEqual(self.content("edited.7z"), b"edited")
        self.assertIn("The input archive changed during editing", output)

    @unittest.skipUnless(os.name == "posix", "Requires POSIX permissions")
    def test_existing_archive_keeps_its_permissions(self):
        self.addCleanup(os.umask, os.umask(0o022))
        replace = os.replace
        for cross_device in (False, True):
            with self.subTest(cross_device=cross_device):
                archive = self.make_archive(f"archive-{cross_device}.7z")
                archive.chmod(0o600)

                def replace_file(source, destination):
                    if cross_device and Path(source).name == archive.name:
                        raise OSError(EXDEV, "Simulated cross-device move")
                    replace(source, destination)

                with patch("os.replace", side_effect=replace_file):
                    status, output = self.edit_archive(archive.name, "wq")

                self.assertEqual(status, 0, output)
                self.assertEqual(archive.stat().st_mode & 0o777, 0o600)
                self.assertEqual(self.content(archive.name), b"edited")

    @unittest.skipUnless(os.name == "posix", "Requires POSIX permissions")
    def test_renamed_archive_keeps_input_permissions(self):
        self.addCleanup(os.umask, os.umask(0o022))
        archive = self.make_archive("archive.7z")
        archive.chmod(0o600)
        renamed = self.root / "renamed.7z"

        status, output = self.edit_archive(archive.name, "mv", renamed.name, "wq")

        self.assertEqual(status, 0, output)
        self.assertEqual(renamed.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.content(renamed.name), b"edited")
        self.assertFalse(archive.exists())

    def test_interrupted_copy_keeps_existing_archive(self):
        archive = self.make_archive("archive.7z")
        original = archive.read_bytes()

        def partial_copy(source, destination, **options):
            Path(destination).write_bytes(b"partial copy")
            raise OSError(ENOSPC, "Simulated disk full")

        with (
            patch("os.replace", side_effect=OSError(EXDEV, "Simulated cross-device move")),
            patch("shutil.copyfile", side_effect=partial_copy),
        ):
            status, output = self.edit_archive(archive.name, "wq", "q")

        self.assertEqual(status, 0, output)
        self.assertIn("Simulated disk full", output)
        self.assertEqual(archive.read_bytes(), original)

    def test_log_alias_leaves_input_archive_intact(self):
        archive = self.make_archive("archive.7z")
        original = archive.read_bytes()

        status, output = self.edit_archive(archive.name, "q", options=("--log", "./archive.7z"))

        self.assertEqual(status, 1, output)
        self.assertIn("distinct from the input archive", output)
        self.assertEqual(archive.read_bytes(), original)

    def test_save_keeps_extensionless_filename(self):
        archive = self.make_archive("archive")

        status, output = self.edit_archive(archive.name, "wq")

        self.assertEqual(status, 0, output)
        self.assertEqual(self.content(archive.name), b"edited")
        self.assertFalse((self.root / "archive.7z").exists())

    def test_rename_preserves_spaces_in_unicode_filename(self):
        source = self.make_archive("音乐 source.7z")
        destination = "  演奏 draft.7z"

        status, output = self.edit_archive(source.name, "mv", destination, "wq")

        self.assertEqual(status, 0, output)
        self.assertTrue((self.root / destination).is_file(), output)
        self.assertFalse((self.root / destination.strip()).exists())
        self.assertEqual(self.content(destination), b"edited")


if __name__ == "__main__":
    unittest.main()
