import os
import plistlib
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

from scripts import install_macos_app


class InstallMacOSAppTests(unittest.TestCase):
    def test_build_info_plist_contains_required_bundle_keys(self):
        plist = install_macos_app.build_info_plist()
        self.assertEqual("PRTG Monitor TUI", plist["CFBundleName"])
        self.assertEqual("PRTG Monitor TUI", plist["CFBundleDisplayName"])
        self.assertEqual("com.prtg.monitor.tui", plist["CFBundleIdentifier"])
        self.assertEqual("prtg-monitor-tui", plist["CFBundleExecutable"])
        self.assertEqual("AppIcon", plist["CFBundleIconFile"])
        self.assertEqual("APPL", plist["CFBundlePackageType"])
        self.assertTrue(plist["NSHighResolutionCapable"])

    def test_launcher_scripts_are_portable_without_hardcoded_checkout_paths(self):
        launcher = install_macos_app.build_macos_launcher_script()
        self.assertTrue(launcher.startswith("#!/bin/sh\n"))
        self.assertIn("open -a Terminal", launcher)
        self.assertIn("launch_tui.command", launcher)
        self.assertNotIn("/Users/", launcher)

        cmd_script = install_macos_app.build_terminal_command_script("/usr/bin/python3")
        self.assertTrue(cmd_script.startswith("#!/bin/sh\n"))
        self.assertIn("/usr/bin/python3", cmd_script)
        self.assertIn("$SCRIPT_DIR/prtg_tui.py", cmd_script)
        self.assertNotIn("/Users/", cmd_script)

    def test_build_app_bundle_creates_complete_self_contained_layout(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            repo_dir = os.path.join(tmpdir, "repo")
            dest_dir = os.path.join(tmpdir, "Applications")
            os.makedirs(repo_dir, exist_ok=True)
            for name in ("prtg_tui.py", "prtg_api.py", "prtg_monitor.py"):
                with open(os.path.join(repo_dir, name), "w", encoding="utf-8") as f:
                    f.write(f"# {name}\n")
            icon_png = os.path.join(tmpdir, "icon.png")
            with open(icon_png, "wb") as f:
                f.write(b"PNG")

            def fake_icns(src, out):
                with open(out, "wb") as f:
                    f.write(b"icns")

            with mock.patch.object(install_macos_app, "generate_icns", side_effect=fake_icns):
                bundle = install_macos_app.build_app_bundle(
                    repo_root=repo_dir,
                    dest_dir=dest_dir,
                    icon_path=icon_png,
                    sign=False,
                    register=False,
                )

            self.assertEqual(os.path.join(dest_dir, "PRTG Monitor TUI.app"), bundle)
            plist_path = os.path.join(bundle, "Contents", "Info.plist")
            with open(plist_path, "rb") as f:
                loaded = plistlib.load(f)
            self.assertEqual("AppIcon", loaded["CFBundleIconFile"])

            exec_path = os.path.join(bundle, "Contents", "MacOS", "prtg-monitor-tui")
            cmd_path = os.path.join(bundle, "Contents", "Resources", "launch_tui.command")
            self.assertEqual(0o755, stat.S_IMODE(os.stat(exec_path).st_mode))
            self.assertEqual(0o755, stat.S_IMODE(os.stat(cmd_path).st_mode))

            for name in ("prtg_tui.py", "prtg_api.py", "prtg_monitor.py", "AppIcon.icns"):
                self.assertTrue(os.path.exists(os.path.join(bundle, "Contents", "Resources", name)))

            stale_path = os.path.join(bundle, "Contents", "Resources", "obsolete.py")
            with open(stale_path, "w", encoding="utf-8") as f:
                f.write("old version\n")
            with open(os.path.join(repo_dir, "prtg_tui.py"), "w", encoding="utf-8") as f:
                f.write("updated source\n")
            with mock.patch.object(install_macos_app, "generate_icns", side_effect=fake_icns):
                bundle2 = install_macos_app.build_app_bundle(
                    repo_root=repo_dir,
                    dest_dir=dest_dir,
                    icon_path=icon_png,
                    sign=False,
                    register=False,
                )
            self.assertEqual(bundle, bundle2)
            self.assertFalse(os.path.exists(stale_path))
            with open(os.path.join(bundle, "Contents", "Resources", "prtg_tui.py"), encoding="utf-8") as f:
                self.assertEqual("updated source\n", f.read())
            self.assertEqual(["PRTG Monitor TUI.app"], os.listdir(dest_dir))

    def test_update_preserves_previous_bundle_on_failure(self):
        for failure in ("copy", "sign", "verify", "swap", "register", "restore"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as tmpdir:
                repo_dir = os.path.join(tmpdir, "repo")
                dest_dir = os.path.join(tmpdir, "Applications")
                os.makedirs(repo_dir)
                for name in install_macos_app.BUNDLED_MODULES:
                    with open(os.path.join(repo_dir, name), "w", encoding="utf-8") as f:
                        f.write("old source\n")

                def fake_icns(src, out):
                    with open(out, "wb") as f:
                        f.write(b"icns")

                with mock.patch.object(install_macos_app, "generate_icns", side_effect=fake_icns):
                    bundle = install_macos_app.build_app_bundle(
                        repo_dir, dest_dir, "icon.png", sign=False, register=False,
                    )
                    old_file = os.path.join(bundle, "Contents", "Resources", "prtg_tui.py")
                    with open(os.path.join(repo_dir, "prtg_tui.py"), "w", encoding="utf-8") as f:
                        f.write("new source\n")

                    real_replace = os.replace

                    def fail_promotion(src, dst):
                        if dst == bundle and (os.path.basename(src) == "PRTG Monitor TUI.app" or failure == "restore"):
                            raise OSError("swap or restore failed")
                        return real_replace(src, dst)

                    def fail_command(argv, **kwargs):
                        if argv[0] == "touch" or (argv[0] == "codesign" and argv[1] == ("--verify" if failure == "verify" else "--force")):
                            raise subprocess.CalledProcessError(1, argv)

                    if failure == "copy":
                        patch = mock.patch.object(install_macos_app.shutil, "copy2", side_effect=OSError("copy failed"))
                    elif failure in ("swap", "restore"):
                        patch = mock.patch.object(install_macos_app.os, "replace", side_effect=fail_promotion)
                    else:
                        patch = mock.patch.object(install_macos_app.subprocess, "run", side_effect=fail_command)

                    with patch, self.assertRaises((OSError, subprocess.SubprocessError)):
                        install_macos_app.build_app_bundle(
                            repo_dir, dest_dir, "icon.png",
                            sign=failure in ("sign", "verify"), register=failure == "register",
                        )

                if failure == "restore":
                    retained = os.listdir(dest_dir)
                    self.assertEqual(1, len(retained))
                    self.assertTrue(retained[0].startswith(".prtgmon_app_"))
                    old_file = os.path.join(dest_dir, retained[0], "previous.app", "Contents", "Resources", "prtg_tui.py")
                else:
                    self.assertEqual(["PRTG Monitor TUI.app"], os.listdir(dest_dir))
                with open(old_file, encoding="utf-8") as f:
                    self.assertEqual("old source\n", f.read())

    def test_invalid_app_names_are_rejected_before_filesystem_changes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            for name in ("", " ", "../escape", "/absolute", "nested/app", "nested\\app", "bad\x00name"):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    install_macos_app.build_app_bundle(tmpdir, tmpdir, "icon.png", app_name=name)
            self.assertEqual([], os.listdir(tmpdir))

    def test_refuses_symlink_or_unrelated_existing_bundle(self):
        for target in ("symlink", "unrelated"):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as tmpdir:
                for name in install_macos_app.BUNDLED_MODULES:
                    with open(os.path.join(tmpdir, name), "w", encoding="utf-8") as f:
                        f.write("source\n")
                bundle = os.path.join(tmpdir, "PRTG Monitor TUI.app")
                if target == "symlink":
                    os.symlink(os.path.join(tmpdir, "missing"), bundle)
                else:
                    os.makedirs(os.path.join(bundle, "Contents"))
                    with open(os.path.join(bundle, "Contents", "Info.plist"), "wb") as f:
                        plistlib.dump({"CFBundleIdentifier": "com.other.app"}, f)
                with mock.patch.object(install_macos_app, "generate_icns") as icon:
                    with self.assertRaises((ValueError, OSError)):
                        install_macos_app.build_app_bundle(tmpdir, tmpdir, "icon.png", sign=False, register=False)
                    icon.assert_not_called()
                self.assertTrue(os.path.lexists(bundle))

    def test_generate_icns_invokes_sips_and_iconutil(self):
        with self.assertRaises(FileNotFoundError):
            install_macos_app.generate_icns("/nonexistent/icon.png", "/tmp/out.icns")

        with tempfile.TemporaryDirectory() as tmpdir:
            src_png = os.path.join(tmpdir, "src.png")
            out_icns = os.path.join(tmpdir, "AppIcon.icns")
            with open(src_png, "wb") as f:
                f.write(b"PNG")

            with mock.patch("subprocess.run") as mock_run:
                install_macos_app.generate_icns(src_png, out_icns)

            self.assertEqual(len(install_macos_app.ICONSET_SIZES) + 1, mock_run.call_count)
            self.assertEqual("sips", mock_run.call_args_list[0][0][0][0])
            self.assertEqual("iconutil", mock_run.call_args_list[-1][0][0][0])


if __name__ == "__main__":
    unittest.main()
