from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
import shutil
import subprocess
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from reference_fixtures import bgzf_block
from newpat_scientific.errors import ValidationError
from newpat_scientific.reference_index import verify_layout
from newpat_scientific.scratch import (
    dnp_environment, existing_alignment_index, prepare_alignment_index, shared_input_indexes,
    verify_reference_indexes, verify_reference_md5,
)


SAMTOOLS = shutil.which("samtools")


class ScientificScratchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.work = self.root / "work"
        self.work.mkdir()
        self.enterContext(patch.dict(os.environ, {}, clear=True))

    @unittest.skipUnless(os.name == "posix", "Shared reference checks serve the Linux runtime")
    def test_reference_layout_reused_only_for_the_same_files_within_one_invocation(self):
        ref = self.work / "genome.fa.gz"
        fai, gzi = Path(str(ref) + ".fai"), Path(str(ref) + ".gzi")
        ref.write_bytes(bgzf_block(b">chr1\nACGT\n") + bgzf_block(b""))
        fai.write_bytes(b"chr1\t4\t6\t4\t5\n")
        gzi.write_bytes(bytes(8))
        with patch("newpat_scientific.reference_index.verify_layout", wraps=verify_layout) as check:
            with shared_input_indexes(self.work):
                with ThreadPoolExecutor(max_workers=4) as pool:
                    list(pool.map(lambda _: verify_reference_indexes(ref, fai, gzi), range(4)))
                self.assertEqual(check.call_count, 1)
            with shared_input_indexes(self.work):
                verify_reference_indexes(ref, fai, gzi)
                self.assertEqual(check.call_count, 2)
                for path in (gzi, fai, ref):
                    with self.subTest(path=path.name):
                        before = path.read_bytes()
                        path.write_bytes(b"invalid")
                        with self.assertRaises(ValidationError):
                            verify_reference_indexes(ref, fai, gzi)
                        path.write_bytes(before)
                        verify_reference_indexes(ref, fai, gzi)

    @unittest.skipUnless(os.name == "posix", "Shared reference dictionaries serve the Linux runtime")
    def test_reference_dictionary_is_built_once_and_invalidated_on_sequence_change(self):
        ref = self.work / "genome.fa"
        ref.write_bytes(b">chr1\nAAAA\n")
        expected = {"chr1": hashlib.md5(b"AAAA", usedforsecurity=False).hexdigest()}
        builds = []

        def write_dict(command):
            self.assertEqual(command[:3], ["samtools", "dict", "-o"])
            seq = ref.read_bytes().splitlines()[1].upper()
            digest = hashlib.md5(seq, usedforsecurity=False).hexdigest()
            Path(command[3]).write_text(f"@SQ\tSN:chr1\tLN:4\tM5:{digest}\n")
            builds.append(digest)
            return 0

        def verify(number):
            verify_reference_md5(Path(f"sample{number}.bam"), expected, ref, self.work, write_dict)

        with shared_input_indexes():
            directory = Path(os.environ["NEWPAT_INPUT_INDEX_DIR"])
            verify_reference_md5(Path("untagged.bam"), {}, ref, self.work, write_dict)
            self.assertFalse(builds)
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(verify, range(4)))
            self.assertEqual(builds, [expected["chr1"]])
            ref.write_bytes(b">chr1\nTTTT\n")
            with self.assertRaisesRegex(ValidationError, r"sample1.bam.*MD5.*chr1"):
                verify(1)
            self.assertEqual(len(builds), 2)
        self.assertFalse(directory.exists())
        self.assertNotIn("NEWPAT_INPUT_INDEX_DIR", os.environ)

    @unittest.skipUnless(os.name == "posix" and SAMTOOLS, "native samtools unavailable")
    def test_full_alignment_index_handles_long_contigs_and_rejects_unsorted_records(self):
        def command(*args):
            return subprocess.run([SAMTOOLS, *map(str, args)], capture_output=True, check=True)

        def runner(args):
            return subprocess.run([SAMTOOLS, *args[1:]], capture_output=True).returncode

        length = 2 ** 29 + 10
        source = self.root / "sample.sam"
        bam = self.root / "sample.bam"
        header = f"@HD\tVN:1.6\n@SQ\tSN:chr1\tLN:{length}\n"
        records = [f"r{i}\t0\tchr1\t{i}\t60\t1M\t*\t0\t0\tA\tI\n" for i in (3, length)]
        source.write_text(header + "".join(records))
        command("view", "-b", "-o", bam, source)
        with shared_input_indexes(self.work):
            index = prepare_alignment_index(bam, {"chr1": length}, runner)
            self.assertEqual(index["format"], "CSI")
            self.assertEqual(command("view", "-c", "-X", bam, index["path"],
                                     f"chr1:{length}-{length}").stdout.strip(), b"1")
            source.write_text(header + "".join(reversed(records)))
            command("view", "-b", "-o", bam, source)
            with self.assertRaisesRegex(ValidationError, r"sample.bam.*ordinamento"):
                prepare_alignment_index(bam, {"chr1": length}, runner)
            self.assertFalse(any(self.root.glob("sample.bam.*")))
            self.assertEqual(len(list(Path(index["path"]).parent.glob("*.csi"))), 1)

    def test_optional_index_ignores_external_indexes_and_changed_input(self):
        source = self.root / "reads.bam"
        source.write_bytes(b"one")
        Path(str(source) + ".bai").write_bytes(b"external")
        with shared_input_indexes(self.work):
            directory = Path(os.environ["NEWPAT_INPUT_INDEX_DIR"])
            with existing_alignment_index(source) as index:
                self.assertIsNone(index)
            self.assertEqual(list(directory.iterdir()), [])

            def build(args):
                Path(args[args.index("-o") + 1]).write_bytes(b"private")
                return 0

            published = prepare_alignment_index(source, {"chr1": 100}, build)
            with self.assertRaisesRegex(ValidationError, "modificato"):
                with existing_alignment_index(source) as index:
                    self.assertEqual(index, Path(published["path"]))
                    replacement = self.root / "replacement.bam"
                    replacement.write_bytes(b"two")
                    stamp = source.stat()
                    os.utime(replacement, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                    replacement.replace(source)
            with existing_alignment_index(source) as index:
                self.assertIsNone(index)

    def test_only_bai_accepts_the_decompression_pool(self):
        for extension, length, suffix, options in [
                ("bam", 2**29, "BAI", ["-b", "-@", "3"]),
                ("bam", 2**29 + 1, "CSI", ["-c"]),
                ("cram", 100, "CRAI", [])]:
            with self.subTest(suffix=suffix), shared_input_indexes(self.work):
                source = self.root / ("input." + extension)
                source.write_bytes(b"sample")

                def build(args):
                    self.assertEqual(args[:args.index("-o")], ["samtools", "index", *options])
                    Path(args[-2]).write_bytes(b"private")

                result = prepare_alignment_index(source, {"chr1": length}, build, extra_threads=3)
                self.assertEqual(result["format"], suffix)
                reused = prepare_alignment_index(source, {"chr1": length}, lambda args: self.fail(args))
                self.assertEqual(reused["path"], result["path"])
                self.assertEqual(reused["action"], "reused")

    @unittest.skipUnless(os.name == "posix" and SAMTOOLS, "native samtools unavailable")
    def test_threaded_bai_matches_serial_and_does_not_publish_a_damaged_block(self):
        bam = self.root / "sample.bam"
        sam = self.root / "sample.sam"
        with sam.open("w") as stream:
            stream.write("@HD\tVN:1.6\tSO:coordinate\n@SQ\tSN:chr1\tLN:100000\n")
            for i in range(1, 12001):
                stream.write(f"r{i}\t0\tchr1\t{i}\t60\t4M\t*\t0\t0\tACGT\tIIII\n")
        subprocess.run([SAMTOOLS, "view", "-b", "-o", str(bam), str(sam)], check=True)
        lengths = {"chr1": 100000}

        def runner(args):
            return subprocess.run([SAMTOOLS, *args[1:]], capture_output=True, timeout=15).returncode

        original = bam.read_bytes()
        with shared_input_indexes(self.work):
            serial = prepare_alignment_index(bam, lengths, runner)
            expected = Path(serial["path"]).read_bytes()
        for threads in (2, 3, 4):
            with self.subTest(threads=threads), shared_input_indexes(self.work):
                result = prepare_alignment_index(bam, lengths, runner, extra_threads=threads)
                self.assertEqual(Path(result["path"]).read_bytes(), expected)

        # Flip a CRC bit in an interior BGZF block, leaving the EOF marker intact.
        data = bytearray(original)
        start = int.from_bytes(data[16:18], "little") + 1
        end = start + int.from_bytes(data[start + 16:start + 18], "little") + 1
        self.assertLess(end, len(data) - 28)
        data[end - 8] ^= 1
        bam.write_bytes(data)
        with shared_input_indexes(self.work):
            with self.assertRaises(ValidationError):
                prepare_alignment_index(bam, lengths, runner, extra_threads=4)
            with existing_alignment_index(bam) as private:
                self.assertIsNone(private)
            self.assertFalse(any(Path(os.environ["NEWPAT_INPUT_INDEX_DIR"]).rglob("*.bai")))

    def test_native_execution_uses_unique_run_disk_directories_and_restores_environment(self):
        os.environ["NEWPAT_DNP_SCRATCH"] = "original"
        created = []
        for _ in range(2):
            with dnp_environment("dnp-call", self.work) as directory:
                created.append(directory)
                self.assertEqual(directory.parent, self.work)
                self.assertEqual(os.environ["NEWPAT_DNP_SCRATCH"], str(directory))
                self.assertEqual(Path(os.environ["NEWPAT_DNP_PILEUP_HELPER"]).name, "dnp_pileup.py")
                (directory / "intermediate").write_bytes(b"temporary scientific data")
            self.assertFalse(directory.exists())
            self.assertEqual(os.environ["NEWPAT_DNP_SCRATCH"], "original")
            self.assertNotIn("NEWPAT_DNP_PILEUP_HELPER", os.environ)
        self.assertNotEqual(*created)

    def test_packaged_execution_uses_configured_volume_and_removes_only_its_directory(self):
        volume = self.root / "volume"
        volume.mkdir()
        sentinel = volume / "preserve"
        sentinel.write_text("keep")
        os.environ["NEWPAT_SCRATCH_ROOT"] = str(volume)
        with self.assertRaises(KeyboardInterrupt):
            with dnp_environment("dnp-call", self.work) as directory:
                self.assertEqual(directory.parent, volume)
                (directory / "partial").write_text("partial")
                raise KeyboardInterrupt
        self.assertFalse(directory.exists())
        self.assertEqual(sentinel.read_text(), "keep")
        self.assertNotIn("NEWPAT_DNP_SCRATCH", os.environ)

    def test_configured_missing_root_never_falls_back_to_run_or_tmp(self):
        os.environ["NEWPAT_SCRATCH_ROOT"] = str(self.root / "missing")
        with self.assertRaises(ValidationError):
            with dnp_environment("dnp-call", self.work):
                self.fail("must not enter")
        self.assertEqual(list(self.work.iterdir()), [])

    def test_other_workflows_do_not_create_scratch_or_override_environment(self):
        for workflow in ("snp-call", "cpi", "contamination"):
            with dnp_environment(workflow, self.work) as directory:
                self.assertIsNone(directory)
                self.assertNotIn("NEWPAT_DNP_SCRATCH", os.environ)
        self.assertEqual(list(self.work.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
