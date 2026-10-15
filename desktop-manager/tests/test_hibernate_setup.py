import unittest

import hibernate_setup


class ParseMeminfoTests(unittest.TestCase):
    def test_memtotal(self):
        self.assertEqual(
            hibernate_setup.parse_memtotal_kib("MemFree: 2 kB\nMemTotal: 16384 kB\n"),
            16384,
        )

    def test_missing_memtotal(self):
        self.assertEqual(hibernate_setup.parse_memtotal_kib("MemFree: 2 kB\n"), 0)


class ParseSwapsTests(unittest.TestCase):
    def test_zram_is_not_persistent(self):
        text = (
            "Filename Type Size Used Priority\n"
            "/dev/zram0 partition 4194300 0 100\n"
            "/swapfile file 16777212 4 -2\n"
        )
        swaps = hibernate_setup.parse_proc_swaps(text)
        self.assertEqual(len(swaps), 2)
        self.assertFalse(swaps[0]["persistent"])
        self.assertTrue(swaps[1]["persistent"])
        self.assertEqual(swaps[1]["size_bytes"], 16777212 * 1024)

    def test_malformed_rows_are_ignored(self):
        self.assertEqual(
            hibernate_setup.parse_proc_swaps("Filename Type Size Used Priority\nbad row\n"),
            [],
        )


class EncryptionDetectionTests(unittest.TestCase):
    def test_mapper_source_is_encrypted(self):
        self.assertTrue(hibernate_setup.filesystem_is_encrypted("/dev/mapper/root", []))

    def test_crypt_stack_is_encrypted(self):
        self.assertTrue(
            hibernate_setup.filesystem_is_encrypted(
                "/dev/dm-0", [{"path": "/dev/dm-0", "type": "crypt", "fstype": "ext4"}]
            )
        )


class BootConfigurationTests(unittest.TestCase):
    def test_kernel_arguments_replace_stale_values(self):
        result = hibernate_setup.ensure_kernel_arguments(
            "root=UUID=one rw resume=/dev/old resume_offset=4\n",
            ["resume=UUID=two", "resume_offset=99"],
        )
        self.assertEqual(
            result,
            "root=UUID=one rw resume=UUID=two resume_offset=99\n",
        )

    def test_resume_hook_is_inserted_before_filesystems(self):
        result = hibernate_setup.ensure_resume_hook(
            "MODULES=()\nHOOKS=(base udev block filesystems fsck)\n"
        )
        self.assertIn("HOOKS=(base udev block resume filesystems fsck)", result)

    def test_existing_resume_hook_is_repositioned(self):
        result = hibernate_setup.ensure_resume_hook(
            "HOOKS=(resume base udev block filesystems fsck)\n"
        )
        self.assertEqual(result, "HOOKS=(base udev block resume filesystems fsck)\n")

    def test_plain_partition_is_not_encrypted(self):
        self.assertFalse(
            hibernate_setup.filesystem_is_encrypted(
                "/dev/nvme0n1p5",
                [{"path": "/dev/nvme0n1p5", "type": "part", "fstype": "ext4"}],
            )
        )


if __name__ == "__main__":
    unittest.main()
