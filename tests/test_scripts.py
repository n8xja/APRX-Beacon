"""Tests for the shell scripts, using temporary copies of the repository."""

import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = ["aprx_beacon.py", "aprx-beacons.conf", "test.sh", "install.sh", "edit.sh", "update.sh"]


def read(path):
    with open(path, encoding="utf-8") as file:
        return file.read()


class Scripts(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = folder.name
        self.source = os.path.join(self.dir, "source")
        self.copy = os.path.join(self.dir, "copy")
        self.program = os.path.join(self.dir, "bin", "aprx_beacon.py")
        self.config = os.path.join(self.dir, "etc", "aprx-beacons.conf")
        self.aprx_conf = os.path.join(self.dir, "etc", "aprx.conf")
        for name in ("source", "bin", "etc"):
            os.mkdir(os.path.join(self.dir, name))
        self.env = dict(os.environ, BEACON_PROGRAM=self.program, BEACON_CONFIG=self.config,
                        APRX_CONFIG=self.aprx_conf, BEACON_EDITOR="/bin/true", HOME=self.dir,
                        GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                        GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        for name in FILES:
            shutil.copy(os.path.join(ROOT, name), self.source)
        with open(os.path.join(self.source, "aprx-beacons.conf"), encoding="utf-8") as file:
            example = file.read()
        self.inject_folder = os.path.join(self.dir, "injected")
        with open(os.path.join(self.source, "aprx-beacons.conf"), "w", encoding="utf-8") as file:
            file.write(example.replace("[settings]\n",
                                       f"[settings]\ninject_folder = {self.inject_folder}\n", 1))
        self.git("init", "-q", "-b", "main")
        self.commit("first")
        self.git("clone", "-q", self.source, self.copy)

    def git(self, *arguments, cwd=None):
        subprocess.run(["git", *arguments], cwd=cwd or self.source, env=self.env, check=True,
                       capture_output=True)

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def publish(self, text="# new\n", name="aprx_beacon.py"):
        with open(os.path.join(self.source, name), "a", encoding="utf-8") as file:
            file.write(text)
        self.commit("second")

    def run_script(self, name, *arguments, status=0):
        done = subprocess.run([os.path.join(self.copy, name), *arguments], cwd="/", env=self.env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True)
        self.assertEqual(done.returncode, status, done.stdout)
        return done.stdout

    def in_copy(self, name):
        return read(os.path.join(self.copy, name))

    def test_test_script(self):
        self.assertIn("tests the example", self.run_script("test.sh"))
        with open(self.config, "w", encoding="utf-8") as file:
            file.write("[a]\nweight = x\n")
        self.assertIn("MISTAKE: line 2", self.run_script("test.sh", status=1))
        self.assertIn("MISTAKE: line 2", self.run_script("edit.sh", status=1))

    def test_edit_uses_the_system_editor(self):
        shutil.copy(os.path.join(ROOT, "aprx-beacons.conf"), self.config)
        editor = os.path.join(self.dir, "editor")
        with open(editor, "w", encoding="utf-8") as file:
            file.write('#!/bin/sh\necho "# edited" >> "$1"\n')
        os.chmod(editor, 0o755)
        self.env.update(BEACON_EDITOR=editor, EDITOR="/bin/false")
        self.run_script("edit.sh")
        self.assertTrue(read(self.config).endswith("# edited\n"))

    def test_install_keeps_config_and_old_version(self):
        with open(self.aprx_conf, "w", encoding="utf-8") as file:
            file.write('<beacon>\n  beacon via WIDE2-1 comment "x"\n# beacon raw "off"\n</beacon>\n')
        out = self.run_script("install.sh")
        self.assertIn('line 2: beacon via WIDE2-1 comment "x"', out)
        self.assertIn(f"exec {self.program}", out)
        self.assertNotIn("off", out)
        self.assertEqual(os.stat(self.inject_folder).st_mode & 0o7777, 0o1777)
        with open(self.config, "a", encoding="utf-8") as file:
            file.write("# mine\n")
        with open(self.program, "w", encoding="utf-8") as file:
            file.write("old version")
        self.run_script("install.sh")
        self.assertEqual(read(self.program + ".old"), "old version")
        self.assertEqual(read(self.program), self.in_copy("aprx_beacon.py"))
        self.assertTrue(read(self.config).endswith("# mine\n"))

    def test_install_uses_the_position_in_aprx_conf(self):
        with open(self.aprx_conf, "w", encoding="utf-8") as file:
            file.write("myloc lat 4000.00N lon 08300.00W\n")
        self.assertIn("position comes from the myloc", self.run_script("install.sh"))
        config = read(self.config)
        self.assertIn("\n#lat      = 3821.90N\n#lon ", config)
        self.assertIn("\nlat    = 3820.00N\n", config)     # the hamfest object keeps its own

    def test_install_has_nothing_to_add_when_aprx_is_set_up(self):
        with open(self.aprx_conf, "w", encoding="utf-8") as file:
            file.write(f"<beacon>\n  beacon via WIDE1-1 exec {self.program}\n</beacon>\n")
        out = self.run_script("install.sh")
        self.assertNotIn("To start using it", out)
        self.assertNotIn("alongside", out)

    def test_update_before_and_after_install(self):
        self.assertIn("already have the newest", self.run_script("update.sh"))
        self.publish()
        self.assertIn("not installed yet", self.run_script("update.sh"))
        self.run_script("install.sh")
        self.publish("# newer\n")
        self.run_script("update.sh")
        self.assertTrue(read(self.program).endswith("# newer\n"))
        self.assertIn("installed version is up to date", self.run_script("update.sh"))

    def test_update_sets_edited_files_aside(self):
        with open(os.path.join(self.copy, "aprx-beacons.conf"), "a", encoding="utf-8") as file:
            file.write("# mine\n")
        self.run_script("update.sh")
        self.assertTrue(self.in_copy("aprx-beacons.conf").endswith("# mine\n"))
        self.publish()
        self.run_script("update.sh")
        self.assertTrue(self.in_copy("aprx_beacon.py").endswith("# new\n"))
        self.assertTrue(self.in_copy("aprx-beacons.conf").endswith("# mine\n"))
        self.publish("# theirs\n", "aprx-beacons.conf")
        self.run_script("update.sh")
        self.assertTrue(self.in_copy("aprx-beacons.conf").endswith("# theirs\n"))
        kept = [name for name in os.listdir(self.copy) if name.startswith("my-changes-")]
        self.assertEqual(len(kept), 1)
        self.assertTrue(self.in_copy(kept[0] + "/aprx-beacons.conf").endswith("# mine\n"))

    def test_update_leaves_a_finished_test_version(self):
        self.git("branch", "trial")
        self.git("fetch", "-q", cwd=self.copy)
        self.git("checkout", "-q", "trial", cwd=self.copy)
        self.publish()
        self.assertIn("test version, trial", self.run_script("update.sh"))
        self.assertFalse(self.in_copy("aprx_beacon.py").endswith("# new\n"))
        self.git("branch", "-D", "trial")
        self.assertIn("moves to the released one", self.run_script("update.sh"))
        self.assertTrue(self.in_copy("aprx_beacon.py").endswith("# new\n"))

    def test_update_to_release_on_request(self):
        self.git("checkout", "-q", "-b", "trial", cwd=self.copy)
        self.git("push", "-q", "origin", "trial", cwd=self.copy)
        self.publish()
        self.run_script("update.sh", "--release")
        self.assertTrue(self.in_copy("aprx_beacon.py").endswith("# new\n"))

    def test_update_will_not_go_back_to_a_release_without_the_scripts(self):
        self.git("checkout", "-q", "-b", "trial", cwd=self.copy)
        self.git("push", "-q", "origin", "trial", cwd=self.copy)
        os.unlink(os.path.join(self.source, "update.sh"))
        self.commit("older release")
        self.assertIn("nothing was changed", self.run_script("update.sh", "--release", status=1))
        self.assertNotIn("--release", self.run_script("update.sh"))
        self.assertTrue(os.path.exists(os.path.join(self.copy, "update.sh")))

    def test_update_problems_are_explained(self):
        shutil.move(self.source, self.source + "-gone")
        self.assertIn("Could not reach GitHub", self.run_script("update.sh", status=1))
        shutil.rmtree(os.path.join(self.copy, ".git"))
        self.assertIn("not made with git clone", self.run_script("update.sh", status=1))


if __name__ == "__main__":
    unittest.main()
