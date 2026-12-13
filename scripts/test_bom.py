"""Offline checks for committed BOMs and the native build / manifest handoff."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

import bom

# Exercise both shell and Python paths without a GPU, registry or package downloads.
DOCKER = """#!/usr/bin/env bash
set -eu
echo "$*" >> calls
case "$1 $2" in
  'image inspect') echo "linux/$ARCH" ;;
  'push '*)
    [[ "$2" == "ghcr.io/aliyun/kvcs/$IMAGE:bom-test-123-1-$ARCH" ]]
    [[ "$ARCH" == amd64 ]] && char=a || char=b
    printf 'tag: digest: sha256:%s size: 100\\n' "$(printf "$char%.0s" {1..64})"
    ;;
  'buildx imagetools')
    if [[ "$3" == create ]]; then
      [[ "$6" == *@sha256:* && "$7" == *@sha256:* ]]
    else
      printf '{"digest":"sha256:%064d","manifests":[' 1
      printf '{"platform":{"os":"linux","architecture":"amd64"},"digest":"sha256:%s"},' "$(printf 'a%.0s' {1..64})"
      printf '{"platform":{"os":"linux","architecture":"arm64"},"digest":"sha256:%s"}]}' "$(printf "${ARM_CHAR:-b}%.0s" {1..64})"
    fi ;;
  'run --rm') echo v0.8.0 ;;
  'pull --platform'|'image rm'|'tag '*|'buildx build') ;;
  *) exit 1 ;;
esac
"""


class TestBom(unittest.TestCase):
    def test_committed_locks(self):
        paths = list(Path("bom").glob("*/bom.yaml"))
        self.assertTrue(paths)
        for path in paths:
            name = path.parent.name
            with self.subTest(bom=name):
                root, inputs = bom.recipes(name)
                bom.check_lock(root, inputs, bom.load(root / "bom.lock.yaml"))
                for arch in bom.ARCHES:
                    out = subprocess.check_output(
                        ["bash", "scripts/build-image.sh", name, "all", arch, "--dry-run"], text=True
                    )
                    self.assertEqual(out.count(f"local-{arch}"), sum(map(len, bom.IMAGES.values())))

    def test_invalid_name(self):
        with self.assertRaisesRegex(ValueError, "Invalid BOM name"):
            bom.recipes("../bom/2026.12")

    def test_build_and_publish(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for path in ("scripts/bom.py", "scripts/build-image.sh"):
                (work / "scripts").mkdir(exist_ok=True)
                shutil.copy(path, work / path)
            root = work / "bom/test"
            shutil.copytree("bom/2026.12", root)
            config = root / "bom.yaml"
            inputs = bom.load(config)
            inputs["vllm"]["mooncake-wheel-version"] = "0.3.14"
            config.write_text(yaml.safe_dump(inputs))
            (work / "bin").mkdir()
            docker = work / "bin/docker"
            docker.write_text(DOCKER)
            docker.chmod(0o755)
            (work / "scripts/scan-secrets.sh").write_text("exit 0\n")
            (work / "docker/mooncake").mkdir(parents=True)
            (work / "docker/mooncake/build.sh").write_text('test "${#MOONCAKE_REF}" = 40\n')
            (work / "docker/vllm").mkdir()
            (work / "docker/vllm/prepare-overlay.sh").write_text(
                'echo "base-image=$VLLM_BASE_REPOSITORY:$BASE_TAG@$BASE_DIGEST" >> "$GITHUB_OUTPUT"\n'
                'echo "overlay-dir=$WORK_DIR" >> "$GITHUB_OUTPUT"\necho stub > "$WORK_DIR/changes.tar"\n'
            )
            env = dict(
                os.environ,
                PATH=f"{work}/bin:{os.environ['PATH']}",
                GITHUB_RUN_ID="123",
                GITHUB_RUN_ATTEMPT="1",
                GITHUB_SHA="a" * 40,
            )
            build = ["bash", "scripts/build-image.sh", "test"]
            publish = ["python3", "-B", "scripts/bom.py", "publish", "test"]
            lock = root / "bom.lock.yaml"
            original = lock.read_bytes()

            def run(args, error=None):
                result = subprocess.run(args, cwd=work, env=env, text=True, capture_output=True)
                if error:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(error, result.stderr)
                    self.assertEqual(lock.read_bytes(), original)
                else:
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

            run([*build, "sglang", "amd64"])
            self.assertNotIn("push ", (work / "calls").read_text())
            run([*build, "all", "amd64", "--push"])
            run([*publish, "all"], "arm64.digest")
            run([*build, "all", "arm64", "--push"])
            calls = work / "calls"
            self.assertIn("pip download", calls.read_text())
            calls.write_text("")
            del inputs["vllm"]["mooncake-wheel-version"]
            config.write_text(yaml.safe_dump(inputs))
            run([*build, "vllm", "amd64"])
            self.assertNotIn("pip download", calls.read_text())
            inputs["vllm"]["mooncake-wheel-version"] = "0.3.14"
            config.write_text(yaml.safe_dump(inputs))
            env["ARM_CHAR"] = "c"
            run([*publish, "all"], "Unexpected manifest")
            del env["ARM_CHAR"]
            previous = bom.load(lock)
            run([*publish, "vllm"])
            updated = bom.load(lock)
            self.assertEqual(updated["kvcs"], previous["kvcs"])
            self.assertEqual(updated["vllm"]["run"], 123)
            run([*publish, "all"])
            self.assertTrue(all(bom.load(lock)[c]["run"] == 123 for c in bom.IMAGES))
            original = lock.read_bytes()
            (root / "sglang/Dockerfile").write_text("FROM scratch\n")
            run([*publish, "vllm"], "Stale lock for sglang")
            inputs["mooncake"]["ref"] = "main"
            config.write_text(yaml.safe_dump(inputs))
            run([*build, "mooncake", "amd64", "--dry-run"], "mooncake.ref")


if __name__ == "__main__":
    unittest.main()
